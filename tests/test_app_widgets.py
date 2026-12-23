"""App widgets: what a reader returns is trimmed to what the board draws, and each person sees only
the widgets, and the states, that are theirs to see."""

from __future__ import annotations

import threading
import time
import unittest
import unittest.mock
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from ctl.home import app_widgets
from ctl.manifest.catalog import cached
from ctl.manifest.models import HomeWidgetSpec


class FiguresTests(unittest.TestCase):
    def test_only_the_drawn_shape_survives(self):
        shaped = app_widgets.figures(
            {
                "stats": [
                    {"label": "Loaded", "value": 2, "tone": "good"},
                    {"label": "", "value": "dropped: no label"},
                    {"label": "Odd tone", "value": "x", "tone": "purple"},
                    "not a stat",
                ],
                "items": [
                    {"title": "llama", "progress": 1.7, "url": "javascript:alert(1)", "secret": "kept out"},
                    {"title": "half", "progress": 0.5, "url": "https://host/item"},
                    {"subtitle": "dropped: no title"},
                ],
                "note": "  spaced   out  ",
                "extra": "ignored",
            }
        )
        self.assertEqual(
            shaped["stats"],
            [
                {"label": "Loaded", "value": "2", "tone": "good"},
                {"label": "Odd tone", "value": "x", "tone": ""},
            ],
        )
        self.assertEqual([item["title"] for item in shaped["items"]], ["llama", "half"])
        # Progress stays between 0 and 1; only web and in-dashboard links are kept.
        self.assertEqual(shaped["items"][0]["progress"], 1.0)
        self.assertEqual(shaped["items"][0]["url"], "")
        self.assertNotIn("secret", shaped["items"][0])
        self.assertEqual(shaped["items"][1]["url"], "https://host/item")
        self.assertEqual(shaped["note"], "spaced out")
        self.assertNotIn("extra", shaped)

    def test_anything_but_a_dict_is_an_empty_widget(self):
        self.assertEqual(app_widgets.figures(None)["stats"], [])
        self.assertEqual(app_widgets.figures(["x"])["items"], [])


class AccessTests(unittest.TestCase):
    def test_administrators_only_widgets_are_not_found_for_others(self):
        operators = next(
            app_widgets.kind_name(app.id, spec.id)
            for app in cached().apps
            for spec in app.manifest.widgets
            if spec.audience == "operators"
        )
        self.assertIsNotNone(app_widgets.find(operators, is_admin=True))
        self.assertIsNone(app_widgets.find(operators, is_admin=False))
        self.assertIsNone(app_widgets.find("no-such-app:widget", is_admin=True))
        self.assertIsNone(app_widgets.find("not a kind", is_admin=True))


class StateTests(unittest.TestCase):
    def setUp(self):
        app = next(app for app in cached().apps if app.manifest.widgets)
        self.widget = app_widgets.Offered(app, HomeWidgetSpec(id="probe", title="Probe", description="A test."))
        app_widgets.forget(self.widget.kind)

    def test_an_app_that_cannot_answer_says_why_without_asking_it(self):
        with patch.object(app_widgets, "_reader", side_effect=AssertionError("must not be asked")):
            for service_state, expected in (
                ("not_installed", "not_installed"),
                ("starting", "starting"),
                ("stopped", "stopped"),
                ("needs_setup", "stopped"),
            ):
                with self.subTest(service_state=service_state):
                    reply = app_widgets.read(self.widget, service_state=service_state, is_admin=True)
                    self.assertEqual(reply["state"], expected)
                    self.assertTrue(reply["detail"])

    def test_figures_are_kept_until_refresh_and_a_reader_bug_shows_no_details(self):
        calls = []

        def reader(_ctx):
            calls.append(1)
            return {"stats": [{"label": "Count", "value": len(calls)}]}

        with patch.object(app_widgets, "_reader", return_value=reader):
            first = app_widgets.read(self.widget, service_state="ready", is_admin=True)
            again = app_widgets.read(self.widget, service_state="ready", is_admin=True)
            self.assertEqual(first, again)
            self.assertEqual(len(calls), 1)
            app_widgets.forget(self.widget.kind)
            self.assertEqual(
                app_widgets.read(self.widget, service_state="ready", is_admin=True)["stats"][0]["value"], "2"
            )

        def broken(_ctx):
            raise KeyError("api_key=secret")

        app_widgets.forget(self.widget.kind)
        with patch.object(app_widgets, "_reader", return_value=broken), self.assertLogs(app_widgets.LOG, "ERROR"):
            reply = app_widgets.read(self.widget, service_state="ready", is_admin=True)
        self.assertEqual(reply["state"], "error")
        self.assertNotIn("secret", reply["detail"])


class SavedFiguresTests(unittest.TestCase):
    """The last figures read stay on the widget, marked, while the app is stopped or cannot answer."""

    def setUp(self):
        app = next(app for app in cached().apps if app.manifest.widgets)
        self.widget = app_widgets.Offered(app, HomeWidgetSpec(id="probe", title="Probe", description="A test."))
        self.store: dict[tuple[str, str], dict] = {}
        fake = {
            "put": lambda scope, name, value, _paths=None: self.store.__setitem__((scope, name), value),
            "get": lambda scope, name, _paths=None: self.store.get((scope, name), {}),
            "names": lambda scope, _paths=None: sorted(name for kept, name in self.store if kept == scope),
            "delete": lambda scope, name, _paths=None: self.store.pop((scope, name), None),
        }
        for name, function in fake.items():
            patcher = patch.object(app_widgets.records, name, side_effect=function)
            patcher.start()
            self.addCleanup(patcher.stop)
        app_widgets.drop_saved(self.widget.app.id)
        self.addCleanup(app_widgets.drop_saved, self.widget.app.id)

    def read(self, state="ready", reader=None, is_admin=True):
        reader = reader or (lambda _ctx: {"stats": [{"label": "Photos", "value": 12}]})
        with patch.object(app_widgets, "_reader", return_value=reader):
            return app_widgets.read(self.widget, service_state=state, is_admin=is_admin)

    def test_a_stopped_app_shows_its_last_figures_with_their_age(self):
        self.assertFalse(self.read("stopped").get("saved"))
        fresh = self.read()
        self.assertFalse(fresh.get("saved"))
        stopped = self.read("stopped")
        self.assertEqual(stopped["state"], "stopped")
        self.assertTrue(stopped["detail"])
        self.assertTrue(stopped["saved"])
        self.assertEqual(stopped["stats"], fresh["stats"])
        self.assertEqual(stopped["updated_at"], fresh["updated_at"])
        # Members' figures are kept apart from administrators'.
        self.assertFalse(self.read("stopped", is_admin=False).get("saved"))

    def test_figures_survive_a_restart_and_an_error_and_go_with_the_data(self):
        self.read()
        app_widgets._saved.clear()  # as after a restart: only the database has them

        def down(_ctx):
            raise app_widgets.WidgetError("Immich did not answer.")

        app_widgets.forget(self.widget.kind)
        reply = self.read(reader=down)
        self.assertEqual((reply["state"], reply["saved"]), ("error", True))
        self.assertEqual(reply["stats"][0]["value"], "12")
        app_widgets.drop_saved(self.widget.app.id)
        self.assertEqual(self.store, {})
        self.assertFalse(self.read("stopped").get("saved"))

    def later(self, reader):
        """What a board gets at once, and then, once the read in the background is done."""
        with patch.object(app_widgets, "_reader", return_value=reader):
            first = app_widgets.read(self.widget, service_state="ready", is_admin=True, wait=False)
            for _ in range(500):
                then = app_widgets.read(self.widget, service_state="ready", is_admin=True, wait=False)
                if not then.get("refreshing"):
                    return first, then
                time.sleep(0.01)
        self.fail("The figures were never read.")

    def test_a_board_never_waits_for_a_slow_app(self):
        asked = threading.Event()

        def slow(_ctx):
            asked.wait(5)
            return {"stats": [{"label": "Photos", "value": 13}]}

        with patch.object(app_widgets, "_reader", return_value=slow):
            first = app_widgets.read(self.widget, service_state="ready", is_admin=True, wait=False)
        self.assertEqual((first["state"], first["refreshing"]), ("loading", True))
        asked.set()
        _first, then = self.later(slow)
        self.assertEqual((then["state"], then["stats"][0]["value"]), ("ok", "13"))

    def test_figures_from_before_a_restart_show_and_are_read_again_only_when_due(self):
        self.read()
        app_widgets._saved.clear()  # as after a restart: only the database has them
        app_widgets._cache.clear()
        never = unittest.mock.Mock(side_effect=AssertionError("asked though its figures are fresh"))
        first, _then = self.later(never)
        self.assertEqual((first["state"], first["stats"][0]["value"]), ("ok", "12"))
        self.assertFalse(first.get("refreshing"))
        # An hour later they still show at once, while new ones are read.
        (name,) = self.store
        self.store[name] = self.store[name] | {"updated_at": time.time() - 3600}
        app_widgets._saved.clear()
        app_widgets._cache.clear()
        first, then = self.later(lambda _ctx: {"stats": [{"label": "Photos", "value": 14}]})
        self.assertEqual((first["stats"][0]["value"], first["refreshing"]), ("12", True))
        self.assertEqual(then["stats"][0]["value"], "14")

    def test_a_refresh_is_never_answered_with_the_figures_from_before_it(self):
        self.read()
        app_widgets.forget(self.widget.kind)
        first, then = self.later(lambda _ctx: {"stats": [{"label": "Photos", "value": 15}]})
        self.assertTrue(first["refreshing"])
        self.assertEqual(then["stats"][0]["value"], "15")

    def test_a_sleeping_computer_keeps_its_figures_and_says_so(self):
        self.read()
        asleep = self.read("asleep")
        self.assertEqual((asleep["state"], asleep["saved"]), ("stopped", True))
        self.assertIn("asleep", asleep["detail"])

    def test_the_gallery_shows_the_last_figures_without_asking(self):
        self.assertEqual(app_widgets.known(self.widget, is_admin=True), {})
        self.read()
        self.assertEqual(app_widgets.known(self.widget, is_admin=True)["stats"][0]["value"], "12")
        # Administrators' figures are not a member's to see.
        self.assertEqual(app_widgets.known(self.widget, is_admin=False), {})

    def test_unchanged_figures_are_not_written_on_every_refresh(self):
        self.read()
        written = dict(self.store)
        app_widgets.forget(self.widget.kind)
        with patch.object(app_widgets.records, "put", side_effect=AssertionError("written again")):
            self.read()
        self.assertEqual(self.store, written)


class SlideshowTests(unittest.TestCase):
    def test_an_albums_photos_come_from_immichs_search(self):
        photo = {"id": "a" * 36, "type": "IMAGE", "exifInfo": {"city": "Paris", "country": "France"}}
        ctx = MagicMock(settings={"source": "album", "album_id": "b" * 36})
        ctx.get.return_value = []
        ctx.request.return_value = {"assets": {"items": [photo]}}
        slides = app_widgets._reader(cached().get("immich"), SimpleNamespace(id="slideshow"))(ctx)["view"]["slides"]
        self.assertEqual([slide["place"] for slide in slides], ["Paris, France"])
        self.assertEqual(ctx.request.call_args.kwargs["json"]["albumIds"], ["b" * 36])


class TimeWordsTests(unittest.TestCase):
    def test_ago_and_until_read_naturally(self):
        self.assertEqual(app_widgets.ago(time.time() - 30), "just now")
        self.assertEqual(app_widgets.ago(time.time() - 3 * 86400 - 60), "3 days ago")
        self.assertEqual(app_widgets.until(time.time() + 3600 * 5 + 30), "in 5 hours")
        self.assertEqual(app_widgets.ago("not a date"), "")


if __name__ == "__main__":
    unittest.main()
