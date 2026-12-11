import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from apps.outline import widgets as outline
from ctl.home import quotes
from ctl.home.app_widgets import WidgetError
from ctl.host.runtime import RuntimePaths

DAY = date(2026, 12, 11)


class QuoteTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))

    def test_everyone_gets_the_same_built_in_quote_each_day(self) -> None:
        self.assertEqual(
            quotes.today("a", day=DAY, paths=self.paths)["quotes"][0],
            quotes.today("b", day=DAY, paths=self.paths)["quotes"][0],
        )
        self.assertNotEqual(quotes.built_in(DAY), quotes.built_in(date(2026, 12, 12)))

    def test_ai_quotes_follow_the_day_and_can_be_removed(self) -> None:
        reply = '{"text": "Well begun is half done.", "author": "Aristotle"}'
        with mock.patch("ctl.home.home_widgets.complete", return_value=reply):
            quotes.generate("a", day=DAY, paths=self.paths)
        shown = quotes.today("a", day=DAY, paths=self.paths)["quotes"]
        self.assertEqual([item["source"] for item in shown], ["built-in", "ai"])
        quotes.remove("a", shown[0]["text"], day=DAY, paths=self.paths)
        self.assertEqual(
            [item["text"] for item in quotes.today("a", day=DAY, paths=self.paths)["quotes"]],
            ["Well begun is half done."],
        )
        # A new day starts again from the built-in quote alone.
        self.assertEqual(len(quotes.today("a", day=date(2026, 12, 12), paths=self.paths)["quotes"]), 1)

    def test_the_same_ai_quote_twice_is_refused(self) -> None:
        built = quotes.built_in(DAY)
        reply = str(built).replace("'", '"')
        with mock.patch("ctl.home.home_widgets.complete", return_value=reply), self.assertRaises(WidgetError):
            quotes.generate("a", day=DAY, paths=self.paths)

    def test_favourites_outlast_the_day(self) -> None:
        quote = quotes.built_in(DAY)
        quotes.favourite("a", quote, True, paths=self.paths)
        later = quotes.today("a", day=date(2026, 12, 20), paths=self.paths)
        self.assertEqual(later["favourites"][0]["text"], quote["text"])
        self.assertTrue(quotes.today("a", day=DAY, paths=self.paths)["quotes"][0]["favourite"])
        quotes.favourite("a", quote, False, paths=self.paths)
        self.assertEqual(quotes.today("a", day=DAY, paths=self.paths)["favourites"], [])


class JournalPageTests(unittest.TestCase):
    def test_the_writing_is_what_follows_the_quote(self) -> None:
        page = (
            outline._quote_block({"text": "Know thyself.", "author": "Delphi"}) + "\n\nSlept well.\n\n> a quote I typed"
        )
        self.assertEqual(outline._entry_of(page), "Slept well.\n\n> a quote I typed")

    def test_titles(self) -> None:
        self.assertEqual(outline._day_title(DAY), "Fri 11 Dec 2026")
        self.assertEqual(
            outline._dream_title(DAY, "I was flying over a city, then fell"), "11 Dec 2026 · I was flying over a city…"
        )


if __name__ == "__main__":
    unittest.main()
