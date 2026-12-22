import dataclasses
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from ctl.automations import builtin, engine
from ctl.home.app_widgets import NeedsSetup
from ctl.home.widget_fields import Field
from ctl.host.runtime import RuntimePaths

PERSON = {"uid": "u1", "email": "sam@example.com", "name": "Sam Lee", "is_admin": False}


class EngineTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))
        self.found = [engine.Proposal("a", "Add milk"), engine.Proposal("b", "Add eggs")]
        self.applied: list[dict] = []
        self.item = engine.Automation(
            id="groceries",
            title="Groceries",
            sentence="Adds groceries.",
            needs=(),
            find=lambda run: list(self.found),
            apply=lambda run, data: self.applied.append(data) or "Added",
            fields=(Field("list", "text", "List", default="Shopping"),),
        )
        patches = (
            mock.patch.object(engine, "_all", return_value={"groceries": self.item}),
            mock.patch.object(engine, "_tell"),
            mock.patch.object(engine, "_person", return_value=PERSON),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def overview(self) -> dict:
        return engine.overview("u1", is_admin=False, paths=self.paths)

    def test_settings_start_off_and_asking(self) -> None:
        card = self.overview()["automations"][0]
        self.assertEqual(card["settings"], {"on": False, "ask": True, "list": "Shopping"})
        engine.configure("u1", "groceries", {"on": True, "list": "Weekly", "junk": 1}, is_admin=False, paths=self.paths)
        self.assertEqual(self.overview()["automations"][0]["settings"], {"on": True, "ask": True, "list": "Weekly"})

    def test_new_things_wait_for_an_ok_and_are_offered_once(self) -> None:
        engine.run_one(PERSON, self.item, paths=self.paths)
        engine.run_one(PERSON, self.item, paths=self.paths)
        pending = self.overview()["pending"]
        self.assertEqual([item["title"] for item in pending], ["Add milk", "Add eggs"])
        self.assertEqual(engine.decide("u1", pending[0]["id"], True, is_admin=False, paths=self.paths), "Added")
        engine.decide("u1", pending[1]["id"], False, is_admin=False, paths=self.paths)
        self.assertEqual(len(self.applied), 1)
        self.assertEqual(self.overview()["pending"], [])
        with self.assertRaises(engine.AutomationError):
            engine.decide("u1", pending[1]["id"], True, is_admin=False, paths=self.paths)

    def test_without_asking_it_is_done_at_once(self) -> None:
        engine.configure("u1", "groceries", {"on": True, "ask": False}, is_admin=False, paths=self.paths)
        engine.run_one(PERSON, self.item, paths=self.paths)
        self.assertEqual(len(self.applied), 2)
        self.assertEqual(self.overview()["runs"][0]["done"], 2)

    def test_a_missing_key_is_noted_not_raised(self) -> None:
        def missing(_run):
            raise NeedsSetup("Paste your key first.")

        broken = engine.Automation("groceries", "G", "s", (), missing, lambda run, data: "")
        self.assertEqual(engine.run_one(PERSON, broken, paths=self.paths), "Paste your key first.")
        self.assertFalse(self.overview()["runs"][0]["ok"])

    def test_a_choice_made_during_a_run_is_kept(self) -> None:
        engine.configure("u1", "groceries", {"on": True}, is_admin=False, paths=self.paths)

        def find(_run):
            engine.configure("u1", "groceries", {"on": False, "list": "Weekly"}, is_admin=False, paths=self.paths)
            return list(self.found)

        engine.run_one(PERSON, dataclasses.replace(self.item, find=find), paths=self.paths)
        overview = self.overview()
        self.assertEqual(overview["automations"][0]["settings"], {"on": False, "ask": True, "list": "Weekly"})
        self.assertEqual(overview["pending"], [])  # switched off: nothing more is offered

    def test_the_run_button_works_while_it_is_off(self) -> None:
        engine.run_one(PERSON, self.item, paths=self.paths)
        self.assertEqual(len(self.overview()["pending"]), 2)

    def test_a_double_click_adds_once(self) -> None:
        engine.run_one(PERSON, self.item, paths=self.paths)
        first = self.overview()["pending"][0]["id"]

        def apply(_run, data):
            self.applied.append(data)
            with self.assertRaises(engine.AutomationError):
                engine.decide("u1", first, True, is_admin=False, paths=self.paths)
            return "Added"

        with mock.patch.object(engine, "_all", return_value={"groceries": dataclasses.replace(self.item, apply=apply)}):
            engine.decide("u1", first, True, is_admin=False, paths=self.paths)
        self.assertEqual(len(self.applied), 1)

    def test_two_runs_at_once_add_each_thing_once(self) -> None:
        engine.configure("u1", "groceries", {"on": True, "ask": False}, is_admin=False, paths=self.paths)

        def find(_run):
            engine.run_one(PERSON, self.item, paths=self.paths)
            return list(self.found)

        engine.run_one(PERSON, dataclasses.replace(self.item, find=find), paths=self.paths)
        self.assertEqual(len(self.applied), 2)

    def test_what_could_not_be_added_waits_again(self) -> None:
        engine.run_one(PERSON, self.item, paths=self.paths)
        before = self.overview()["pending"]

        def apply(_run, _data):
            raise NeedsSetup("Paste your key first.")

        with (
            mock.patch.object(engine, "_all", return_value={"groceries": dataclasses.replace(self.item, apply=apply)}),
            self.assertRaises(engine.AutomationError),
        ):
            engine.decide("u1", before[0]["id"], True, is_admin=False, paths=self.paths)
        self.assertCountEqual(self.overview()["pending"], before)

    def test_an_unexpected_failure_is_tried_again_next_time(self) -> None:
        engine.configure("u1", "groceries", {"on": True, "ask": False}, is_admin=False, paths=self.paths)

        def apply(_run, _data):
            raise OSError("app is down")

        with self.assertRaises(OSError):
            engine.run_one(PERSON, dataclasses.replace(self.item, apply=apply), paths=self.paths)
        engine.run_one(PERSON, self.item, paths=self.paths)
        self.assertEqual(len(self.applied), 2)

    def test_household_automations_are_for_administrators(self) -> None:
        household = engine.Automation("groceries", "G", "s", (), lambda run: [], lambda run, data: "", household=True)
        with mock.patch.object(engine, "_all", return_value={"groceries": household}):
            self.assertEqual(engine.overview("u1", is_admin=False, paths=self.paths)["automations"], [])
            with self.assertRaises(engine.AutomationError):
                engine.configure("u1", "groceries", {"on": True}, is_admin=False, paths=self.paths)


class DailyTests(unittest.TestCase):
    def test_a_daily_one_is_due_once_after_its_time(self) -> None:
        brief = next(item for item in builtin.AUTOMATIONS if item.id == "morning-brief")
        at = datetime(2026, 12, 11, 7, 5)
        self.assertTrue(engine._due_daily(brief, {"time": "07:00"}, {}, at))
        self.assertFalse(engine._due_daily(brief, {"time": "07:30"}, {}, at))
        self.assertFalse(
            engine._due_daily(brief, {"time": "07:00"}, {"last_daily": {"morning-brief": "2026-12-11"}}, at)
        )


class BuiltinTests(unittest.TestCase):
    def run_with(self, steps: dict, settings: dict | None = None, done: set | None = None) -> engine.Run:
        run = engine.Run("u1", "", "Sam", False, settings or {}, RuntimePaths(), done or set())
        run.step = lambda capability, name: steps[(capability, name)]  # type: ignore[method-assign]
        return run

    def test_renewals_go_on_the_day_before(self) -> None:
        run = self.run_with(
            {
                ("subscriptions", "renewals"): lambda days: [
                    {"id": "1", "name": "Films", "price": "9.99", "currency": "CAD", "date": "2026-12-20"}
                ]
            }
        )
        found = builtin._renewals(run)
        self.assertEqual(found[0].key, "1:2026-12-20")
        with mock.patch.object(builtin, "_all_day") as added:
            builtin._add_renewal(run, found[0].data)
        self.assertEqual(added.call_args.args[1:], ("Films renews tomorrow · 9.99 CAD", date(2026, 12, 19)))

    def test_bills_already_offered_are_not_read_again(self) -> None:
        documents = [{"id": 7, "title": "Hydro", "content": "Total 84.20 due 2026-12-20"}]
        run = self.run_with({("documents", "bills"): lambda tag: documents}, done={"7"})
        with mock.patch.object(builtin, "_read_bill") as read:
            self.assertEqual(builtin._bills(run), [])
        read.assert_not_called()

    def test_a_bill_goes_to_the_calendar_and_the_budget(self) -> None:
        documents = [{"id": 8, "title": "Hydro", "content": "..."}]
        added: list = []
        run = self.run_with(
            {("documents", "bills"): lambda tag: documents, ("budget", "add_bill"): lambda *args: added.append(args)}
        )
        with mock.patch.object(
            builtin, "_read_bill", return_value={"payee": "Hydro One", "amount": "84.2", "due": "2026-12-20"}
        ):
            found = builtin._bills(run)
        self.assertEqual(found[0].title, "Hydro One: 84.20 due Sun 20 Dec")
        with mock.patch.object(builtin, "_all_day") as calendar:
            builtin._add_bill(run, found[0].data)
        self.assertEqual(calendar.call_args.args[1], "Pay Hydro One · 84.20")
        self.assertEqual(added[0][:2], (84.2, "Hydro One"))

    def test_meals_list_only_what_is_missing(self) -> None:
        run = self.run_with(
            {
                ("recipes", "ingredients"): lambda days: [{"name": "Rice"}, {"name": "Eggs"}],
                ("inventory", "missing"): lambda names: [name for name in names if name != "Rice"],
            }
        )
        found = builtin._meals(run)
        self.assertEqual(found[0].data, {"names": ["Eggs"]})
        self.assertIn("Add 1 to the shopping list", found[0].title)

    def test_ready_to_watch_is_only_for_who_asked(self) -> None:
        ready = [
            {"id": "1", "title": "Film", "email": "sam@example.com"},
            {"id": "2", "title": "Other", "email": "ann@example.com"},
        ]
        run = self.run_with({("media_requests", "ready"): lambda: ready})
        run.email = "Sam@Example.com"
        self.assertEqual([item.key for item in builtin._downloads(run)], ["1"])

    def test_away_mode_follows_the_calendar(self) -> None:
        run = self.run_with({})
        reading = {"paired": True, "can_choose_comfort": True, "comfort": "home"}
        with (
            mock.patch("ctl.home.thermostat.status", mock.AsyncMock(return_value=reading)),
            mock.patch.object(builtin, "_away_today", side_effect=lambda _run, day: day == date.today()),
        ):
            found = builtin._away(run)
        self.assertEqual(found[0].data, {"comfort": "away"})

    def test_the_journal_review_waits_for_its_day(self) -> None:
        run = self.run_with({("wiki", "week_entries"): lambda days: [{"day": "Mon", "text": "Good day"}]})
        run.settings = {"day": str((date.today().weekday() + 1) % 7)}
        self.assertEqual(builtin._review(run), [])

    def test_photo_trips_need_a_home(self) -> None:
        with self.assertRaises(NeedsSetup):
            builtin._trips(self.run_with({}))


class PhotoTests(unittest.TestCase):
    def test_a_receipt_files_adds_and_stocks(self) -> None:
        from ctl.automations import photos

        reply = {
            "kind": "receipt",
            "store": "Corner Shop",
            "total": "23.5",
            "items": [{"name": "Milk", "quantity": "2"}, {"name": ""}],
        }
        found = photos.proposals(reply, "abc.jpg", {"paperless": True, "budget": True, "stock": True})
        self.assertEqual(
            [item.title for item in found],
            [
                "File the receipt from Corner Shop in Paperless",
                "Add 23.50 from Corner Shop to Actual Budget",
                "Add 1 to Grocy: Milk",
            ],
        )
        self.assertEqual(found[2].data["items"], [{"name": "Milk", "quantity": 2}])
        self.assertEqual(
            len(photos.proposals(reply, "abc.jpg", {"paperless": False, "budget": False, "stock": False})), 0
        )

    def test_a_product_label_goes_to_homebox(self) -> None:
        from ctl.automations import photos

        reply = {"kind": "product", "product": {"name": "Dishwasher", "warranty_until": "2028-05-01"}}
        found = photos.proposals(reply, "abc.jpg", {})
        self.assertEqual([item.title for item in found], ["Add Dishwasher to HomeBox, warranty until 2028-05-01"])

    def test_without_a_seeing_model_it_says_what_to_do(self) -> None:
        from ctl.automations import photos

        quiet = mock.patch("ctl.ai.local_models.vision", return_value={"source": "", "model": ""})
        with quiet, self.assertRaises(engine.AutomationError):
            photos.send({"uid": "u1"}, b"x", "image/jpeg", RuntimePaths(Path(tempfile.mkdtemp())))


if __name__ == "__main__":
    unittest.main()
