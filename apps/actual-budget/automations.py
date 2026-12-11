"""Actual Budget's steps for Mu3Lab's automations (ctl/automations): a bill to pay, added to the
person's own budget as an uncleared payment (signed in the way its Budget widget is)."""

from __future__ import annotations

import importlib.util
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from actual.queries import create_transaction, get_accounts

from ctl.home.app_widgets import WidgetContext, WidgetError


def _widgets() -> Any:
    spec = importlib.util.spec_from_file_location(
        "mu3lab_actual_widgets_for_automations", Path(__file__).with_name("widgets.py")
    )
    if spec is None or spec.loader is None:
        raise WidgetError("Actual Budget's sign-in could not be loaded.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def add_bill(ctx: WidgetContext, amount: float, payee: str, day: date, note: str = "") -> str:
    def add(actual: Any) -> str:
        accounts = list(get_accounts(actual.session, closed=False, off_budget=False))
        if not accounts:
            raise WidgetError("Make an account in Actual Budget first.")
        create_transaction(
            actual.session,
            day,
            accounts[0],
            payee or None,
            f"From Paperless: {note}"[:200] if note else "From Paperless",
            None,
            -Decimal(str(amount)).quantize(Decimal("0.01")),
            cleared=False,
        )
        actual.commit()
        return accounts[0].name or "your account"

    return _widgets()._with_budget(ctx, add)
