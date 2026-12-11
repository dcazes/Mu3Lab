import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ctl.home.app_widgets import WidgetError

spec = importlib.util.spec_from_file_location("budget_widgets", Path("apps/actual-budget/widgets.py"))
budget = importlib.util.module_from_spec(spec)
spec.loader.exec_module(budget)


class AddPurchaseTests(unittest.TestCase):
    def _add(self, amount: object) -> object:
        ctx = SimpleNamespace(payload={"amount": amount, "payee": " Corner  shop "})
        with mock.patch.object(budget, "_with_budget", side_effect=lambda _ctx, work: "sent") as sent:
            return budget.budget_action(ctx, "add"), sent

    def test_amounts_must_be_a_positive_number(self) -> None:
        for wrong in ("", "abc", "-4", "0"):
            with self.assertRaises(WidgetError):
                self._add(wrong)

    def test_a_good_amount_goes_to_actual(self) -> None:
        reply, sent = self._add("12.5")
        self.assertEqual(reply, "sent")
        sent.assert_called_once()

    def test_only_add_is_offered(self) -> None:
        with self.assertRaises(WidgetError):
            budget.budget_action(SimpleNamespace(payload={}), "delete")


if __name__ == "__main__":
    unittest.main()
