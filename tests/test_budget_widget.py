import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx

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


class SignInTests(unittest.TestCase):
    def _with(self, *opened: object) -> tuple[object, mock.Mock]:
        """``_with_budget`` when opening the budget gives ``opened`` in turn (an HTTP status, or a budget)."""
        replies = [
            httpx.HTTPStatusError("", request=mock.Mock(), response=httpx.Response(item))
            if isinstance(item, int)
            else item
            for item in opened
        ]
        ctx = SimpleNamespace(paths=None, uid="laura-uid")
        with (
            mock.patch.object(budget, "SecretStore") as store,
            mock.patch.object(budget, "_open", side_effect=replies),
            mock.patch.object(budget, "_mint", return_value="new") as mint,
        ):
            store.return_value.get.return_value = "forgotten"
            try:
                return budget._with_budget(ctx, lambda _actual: "figures"), mint
            except WidgetError as exc:
                return exc, mint

    def test_a_forgotten_sign_in_is_made_again_once(self) -> None:
        reply, mint = self._with(401, mock.MagicMock())
        self.assertEqual(reply, "figures")
        mint.assert_called_once()
        reply, mint = self._with(401, 401)
        self.assertIsInstance(reply, WidgetError)
        mint.assert_called_once()

    def test_any_other_refusal_makes_no_new_sign_in(self) -> None:
        reply, mint = self._with(500)
        self.assertIsInstance(reply, WidgetError)
        mint.assert_not_called()


if __name__ == "__main__":
    unittest.main()
