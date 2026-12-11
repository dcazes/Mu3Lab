# One person's Mealie for leaving for good (apps/mealie/hooks.py), Python on stdin in the Mealie
# container: "export <email>" prints their favourite and rated recipes (by slug) as MU3LAB_OUTPUT
# data=<base64 JSON>; "restore <email>" puts MU3LAB_PAYLOAD (that JSON, prepended by the hooks) back
# on their new account; "delete <email>" deletes their account. The recipes, meal plans and shopping
# lists are the household's and stay.
import base64
import json
import sys

from mealie.db.db_setup import session_context
from mealie.db.models.recipe.recipe import RecipeModel
from mealie.db.models.users.user_to_recipe import UserToRecipe
from mealie.db.models.users.users import User
from mealie.repos.all_repositories import get_repositories
from sqlalchemy import func, select

step = sys.argv[1] if len(sys.argv) > 1 else ""
email = (sys.argv[2] if len(sys.argv) > 2 else "").strip().lower()
if not email:
    raise SystemExit("MU3LAB_ERROR the person's email is missing")
with session_context() as db:
    user = db.execute(select(User).where(func.lower(User.email) == email)).scalars().first()
    if step == "export":
        if user is None:
            print("MU3LAB_OUTPUT none=yes")
            raise SystemExit(0)
        rows = db.execute(select(UserToRecipe).where(UserToRecipe.user_id == user.id)).scalars().all()
        kept = [{"slug": row.recipe.slug, "rating": row.rating, "favourite": bool(row.is_favorite)} for row in rows]
        print(f"MU3LAB_OUTPUT count={len(kept)}")
        print("MU3LAB_OUTPUT data=" + base64.b64encode(json.dumps(kept).encode()).decode())
    elif step == "restore":
        if user is None:
            raise SystemExit("MU3LAB_ERROR NOT_YET they haven't opened Mealie yet")
        kept = json.loads(base64.b64decode(MU3LAB_PAYLOAD))  # noqa: F821 - prepended by the hooks
        back = 0
        for item in kept:
            recipe = (
                db.execute(
                    select(RecipeModel).where(RecipeModel.slug == item["slug"], RecipeModel.group_id == user.group_id)
                )
                .scalars()
                .first()
            )
            if recipe is None:
                continue  # the household deleted it meanwhile
            row = (
                db.execute(
                    select(UserToRecipe).where(UserToRecipe.user_id == user.id, UserToRecipe.recipe_id == recipe.id)
                )
                .scalars()
                .first()
            )
            if row is None:
                row = UserToRecipe(session=db, user_id=user.id, recipe_id=recipe.id, is_favorite=False)
                db.add(row)
            row.rating = item["rating"]
            row.is_favorite = item["favourite"]
            back += 1
        db.commit()
        print(f"MU3LAB_OUTPUT count={back}")
    elif step == "delete":
        if user is None:
            print("MU3LAB_OUTPUT none=yes")
            raise SystemExit(0)
        get_repositories(db, group_id=user.group_id, household_id=user.household_id).users.delete(user.id)
        print("MU3LAB_OUTPUT deleted=yes")
    else:
        raise SystemExit("MU3LAB_ERROR unknown step")
