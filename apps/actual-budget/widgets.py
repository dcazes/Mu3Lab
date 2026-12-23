"""Home widgets for Actual Budget (manifest ``widgets``; ctl/home/app_widgets.py runs them).

Budget: the viewer's own budget this month: spent against budgeted, and the categories they spend
most on, read with actualpy. Actual sends the whole budget file, so it is read every half hour at most.

Actual here signs people in only with Mu3Lab's sign-in (OpenID), which a server can't complete, and
it can't keep a password beside it (setting one switches everyone to passwords). So Mu3Lab gives each
person one long-lived Actual sign-in of their own: the same ``sessions`` row Actual writes when they
sign in, added inside Actual's container, for their own Actual user. It reads only budgets they own
or were given, and is made again if Actual forgets it.
"""

from __future__ import annotations

import json
import tempfile
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
from actual import Actual
from actual.exceptions import ActualError
from actual.queries import create_transaction, get_accounts, get_budgets, get_categories, get_transactions

from ctl.chat import person_connectors
from ctl.home.app_widgets import NeedsSetup, WidgetContext, WidgetError
from ctl.host import actions
from ctl.store.secrets import SecretStore

SERVICE = "actual-server"
# Each person's Actual sign-in, by their Mu3Lab uid (encrypted with Mu3Lab's other secrets).
SESSIONS = "actual-widget-session"
# Run with node inside Actual's container (argv: the Actual user name). Adds a session that never
# expires for that enabled user, signed in the way they sign in (OpenID), and prints its token; the
# token is made there, so it never appears on a command line.
MINT = """
const crypto = require('node:crypto');
const Database = require('better-sqlite3');
const db = new Database('/data/server-files/account.sqlite');
const user = db.prepare('SELECT id FROM users WHERE user_name = ? AND enabled = 1').get(process.argv[1]);
if (!user) { console.log(JSON.stringify({ missing: true })); process.exit(0); }
const token = crypto.randomUUID();
db.prepare("INSERT INTO sessions (token, expires_at, user_id, auth_method) VALUES (?, -1, ?, 'openid')")
  .run(token, user.id);
console.log(JSON.stringify({ token }));
"""


def _money(value: Decimal) -> str:
    return f"{value:,.2f}"


def _username(ctx: WidgetContext) -> str:
    person = next((found for found in person_connectors.household() if found["uid"] == ctx.uid), None)
    if not person:
        raise NeedsSetup("Only people in the household have a budget here.")
    return person["username"]


def _mint(ctx: WidgetContext) -> str:
    code, output = actions.compose_exec(
        ctx.paths.projects / ctx.app.id, SERVICE, ["node", "-e", MINT, _username(ctx)], lambda _line: None, timeout=30
    )
    lines = [line for line in (output or "").splitlines() if line.startswith("{")]
    reply = json.loads(lines[-1]) if not code and lines else {}
    if reply.get("missing"):
        raise NeedsSetup("Open Actual Budget once so it knows you; your budget appears here within half an hour.")
    if not reply.get("token"):
        raise WidgetError("Mu3Lab could not sign in to Actual Budget for you.")
    SecretStore(ctx.paths).put(SESSIONS, ctx.uid, str(reply["token"]))
    return str(reply["token"])


def _mine(actual: Actual) -> Any:
    """The budget to show: the viewer's own, else one shared with them (the first Actual lists)."""
    me = actual.validate().data.user_id
    files = [found for found in actual.list_user_files().data if not found.deleted]
    own = [found for found in files if found.owner in (None, me)]
    if not (own or files):
        raise NeedsSetup("You have no budget in Actual yet. Make one there to see it here.")
    return (own or files)[0]


def _month(actual: Actual, start: date, end: date) -> dict[str, Any]:
    """This month's spending by category against each category's budget, the latest transactions,
    and the accounts and categories a new purchase can go to."""
    spent: dict[str, Decimal] = defaultdict(Decimal)
    recent = []
    for transaction in get_transactions(actual.session, start_date=start, end_date=end, transfer=False):
        amount = transaction.get_amount()
        if amount < 0 and transaction.category and not transaction.category.is_income:
            spent[transaction.category.name or "Other"] -= amount
        recent.append(transaction)
    planned: dict[str, Decimal] = defaultdict(Decimal)
    for item in get_budgets(actual.session, month=start):
        category = getattr(item, "category", None)
        if category is not None and not category.is_income:
            planned[category.name or "Other"] += item.get_amount()
    recent.sort(key=lambda item: (item.get_date(), item.sort_order or 0), reverse=True)
    names = sorted(set(spent) | {name for name, amount in planned.items() if amount})
    return {
        "spent": spent,
        "planned": planned,
        "categories": sorted(names, key=lambda name: spent.get(name, Decimal(0)), reverse=True),
        "recent": [
            {
                "date": item.get_date().isoformat(),
                "payee": (item.payee.name if item.payee else "") or (item.notes or ""),
                "amount": float(item.get_amount()),
                "category": item.category.name if item.category else "",
            }
            for item in recent[:6]
        ],
        "accounts": [
            {"id": account.id, "name": account.name or "Account"}
            for account in get_accounts(actual.session, closed=False, off_budget=False)
        ],
        "choices": [
            {"id": category.id, "name": category.name or "Category"}
            for category in get_categories(actual.session, is_income=False)
            if not getattr(category, "hidden", False)
        ],
    }


def _open(ctx: WidgetContext, token: str, folder: str) -> Actual:
    actual = Actual(base_url=ctx.base, token=token, data_dir=folder, timeout=60)
    actual.__enter__()
    actual.set_file(_mine(actual))
    actual.download_budget()
    return actual


def _with_budget(ctx: WidgetContext, work: Any) -> Any:
    """``work(actual)`` on the viewer's budget, signing in again once if Actual forgot the sign-in."""
    token = SecretStore(ctx.paths).get(SESSIONS, ctx.uid) or _mint(ctx)
    for attempt in (0, 1):
        try:
            with tempfile.TemporaryDirectory(prefix="mu3lab-actual-") as folder:
                actual = _open(ctx, str(token), folder)
                try:
                    return work(actual)
                finally:
                    actual.__exit__(None, None, None)
        except httpx.HTTPStatusError as exc:
            # actualpy passes on Actual's own "not signed in" (401), not its AuthorizationError.
            if exc.response.status_code != 401:
                raise WidgetError("Actual Budget did not give your budget.") from None
            if attempt:
                break
            token = _mint(ctx)
        except ActualError:
            raise WidgetError("Actual Budget did not give your budget.") from None
    raise WidgetError("Mu3Lab could not sign in to Actual Budget for you.")


def _month_range() -> tuple[date, date]:
    start = date.today().replace(day=1)
    return start, (start.replace(day=28) + (date.resolution * 4)).replace(day=1)


def budget(ctx: WidgetContext) -> dict[str, Any]:
    start, end = _month_range()
    month = _with_budget(ctx, lambda actual: _month(actual, start, end))
    spent, planned = month["spent"], month["planned"]
    total = sum(spent.values(), Decimal(0))
    budgeted = sum(planned.values(), Decimal(0))
    return {
        "view": {
            "month": f"{start:%B}",
            "spent": float(total),
            "budgeted": float(budgeted),
            "categories": [
                {"name": name, "spent": float(spent.get(name, 0)), "budgeted": float(planned.get(name, 0))}
                for name in month["categories"][:8]
            ],
            "recent": month["recent"],
            "accounts": month["accounts"],
            "choices": month["choices"],
        }
    }


def budget_action(ctx: WidgetContext, action: str) -> dict[str, Any] | None:
    """``add``: a purchase (``amount`` spent, ``payee``, ``category``, ``account`` ids, ``notes``), today."""
    if action != "add":
        raise WidgetError("Actual Budget was asked for something it does not do here.")
    try:
        amount = Decimal(str(ctx.payload.get("amount") or "0")).quantize(Decimal("0.01"))
    except ArithmeticError:
        raise WidgetError("Type the amount as a number, like 12.50.") from None
    if not Decimal("0") < amount < Decimal("1000000"):
        raise WidgetError("Type how much it cost, like 12.50.")
    payee = " ".join(str(ctx.payload.get("payee") or "").split())[:100]
    notes = " ".join(str(ctx.payload.get("notes") or "").split())[:200]
    account_id = str(ctx.payload.get("account") or "")
    category_id = str(ctx.payload.get("category") or "")

    def add(actual: Actual) -> dict[str, Any]:
        accounts = {item.id: item for item in get_accounts(actual.session, closed=False, off_budget=False)}
        categories = {item.id: item for item in get_categories(actual.session, is_income=False)}
        account = accounts.get(account_id) or next(iter(accounts.values()), None)
        if account is None:
            raise WidgetError("Make an account in Actual Budget first.")
        create_transaction(
            actual.session,
            date.today(),
            account,
            payee or None,
            notes,
            categories.get(category_id),
            -amount,
        )
        actual.commit()
        return {"added": float(amount), "account": account.name or ""}

    return _with_budget(ctx, add)
