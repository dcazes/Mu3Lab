# One person's Paperless for leaving for good (apps/paperless-ngx/hooks.py), Python on stdin in the
# webserver container: "key <email>" prints their API token and account id (NOT_YET when they have no
# account yet); "forget <email>" deletes the tags, correspondents and document types they own, and
# their account (the hooks have emptied their documents through the API first).
import os
import sys

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "mu3lab_settings")

import django

django.setup()

from django.contrib.auth import get_user_model  # noqa: E402
from documents.models import Correspondent, DocumentType, Tag  # noqa: E402
from rest_framework.authtoken.models import Token  # noqa: E402

step = sys.argv[1] if len(sys.argv) > 1 else ""
email = (sys.argv[2] if len(sys.argv) > 2 else "").strip()
if not email:
    raise SystemExit("MU3LAB_ERROR the person's email is missing")
users = list(get_user_model().objects.filter(email__iexact=email)[:2])
if len(users) > 1:
    raise SystemExit("MU3LAB_ERROR more than one Paperless account has that email")
user = users[0] if users else None
if step == "key":
    if user is None:
        raise SystemExit("MU3LAB_ERROR NOT_YET they haven't opened Paperless yet")
    # The same token their chat tools use (provision.py), so making it changes nothing for them.
    token, _ = Token.objects.get_or_create(user=user)
    print("MU3LAB_OUTPUT api_key=" + token.key)
    print(f"MU3LAB_OUTPUT user={user.id}")
elif step == "forget":
    if user is None:
        print("MU3LAB_OUTPUT none=yes")
    else:
        for model in (Tag, Correspondent, DocumentType):
            model.objects.filter(owner=user).delete()
        user.delete()
        print("MU3LAB_OUTPUT deleted=yes")
else:
    raise SystemExit("MU3LAB_ERROR unknown step")
