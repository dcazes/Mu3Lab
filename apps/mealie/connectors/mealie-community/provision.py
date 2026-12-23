# Prints a five-year Mealie API token for the administrator who installed Mealie, found by email. Every Mu3Lab
# administrator is one in Mealie too, so there can be several.
import sys
from datetime import timedelta

from mealie.core.security import create_access_token
from mealie.db.db_setup import session_context
from mealie.db.models.users.users import LongLiveToken, User
from sqlalchemy import select

with session_context() as db:
    admins = list(db.execute(select(User).where(User.admin == True)).scalars())  # noqa: E712
    email = (sys.argv[1] if len(sys.argv) > 1 else "").strip().lower()
    # A sole administrator is the owner whatever address their Mealie account has.
    users = [user for user in admins if user.email.strip().lower() == email] or admins
    if len(users) != 1:
        raise SystemExit("MU3LAB_ERROR The person who installed Mealie is not one of its administrators")
    user = users[0]
    db.query(LongLiveToken).filter(LongLiveToken.user_id == user.id, LongLiveToken.name == "Mu3Lab MCP").delete()
    token, _ = create_access_token({"long_token": True, "id": str(user.id), "name": "Mu3Lab MCP"}, timedelta(days=1825))
    db.add(LongLiveToken(name="Mu3Lab MCP", token=token, user_id=user.id))
    db.commit()
    print("MU3LAB_OUTPUT api_token=" + token)
