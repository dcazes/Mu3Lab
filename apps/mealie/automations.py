"""Mealie's steps for Mu3Lab's automations (ctl/automations): what this week's planned meals need, with
the token Mu3Lab made in Mealie (the household's meal plan)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from aiomealie import MealieClient, MealieError

from ctl.home.app_widgets import WidgetContext, WidgetError, run

CONNECTOR = "mealie-community"
TOKEN_ENV = "MEALIE_API_TOKEN"


async def _ingredients(ctx: WidgetContext, days: int) -> list[dict[str, Any]]:
    token = ctx.credentials(CONNECTOR).get(TOKEN_ENV, "")
    if not token:
        raise WidgetError("Mu3Lab's Mealie token is missing; reinstall Mealie from its page in Apps.")
    client = MealieClient(f"http://127.0.0.1:{ctx.app.manifest.service.local_port}", token)
    today = date.today()
    found: dict[str, dict[str, Any]] = {}
    try:
        plan = (await client.get_mealplans(start_date=today, end_date=today + timedelta(days=days))).items
        for meal in plan:
            if not meal.recipe or not meal.recipe.slug:
                continue
            recipe = await client.get_recipe(meal.recipe.slug)
            for ingredient in recipe.ingredients:
                name = (ingredient.food.name if ingredient.food else "") or ingredient.note or ""
                name = name.strip()
                if name:
                    found.setdefault(name.casefold(), {"name": name, "for": recipe.name})
    except MealieError:
        raise WidgetError("Mealie did not give its meal plan.") from None
    finally:
        await client.close()
    return list(found.values())


def ingredients(ctx: WidgetContext, days: int) -> list[dict[str, Any]]:
    """Each ingredient the next ``days`` of planned meals use, once, with a recipe it is for."""
    return run(_ingredients(ctx, days))
