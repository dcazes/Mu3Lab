# One person's AdventureLog for leaving for good (apps/adventurelog/hooks.py), Python on stdin in
# the app container, with AdventureLog's own account backup:
#   exists <email>          exists=yes|no
#   export <email>          its backup zip (every record they own, with media) written to
#                           media/mu3lab-exports/<id>.zip for the hooks to carry out
#   import <email> <name>   restores media/mu3lab-exports/<name> into their account (it replaces what
#                           is there, so a repeat changes nothing); NOT_YET with no account
#   delete <email>          deletes their account and everything they own
#   clean <name>            removes media/mu3lab-exports/<name>
import os
import re
import secrets
import sys

os.chdir("/code")
sys.path.insert(0, "/code")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "main.mu3lab_settings")

import django  # noqa: E402

django.setup()

from adventures.services.backup import export_account_backup, restore_account_backup  # noqa: E402
from allauth.socialaccount.models import SocialAccount  # noqa: E402
from users.models import CustomUser  # noqa: E402

PASSING = "/code/media/mu3lab-exports"
step, email, name = [*sys.argv[1:], "", "", ""][:3]


def person():
    accounts = CustomUser.objects.filter(email__iexact=email.strip())
    # As provision.py: the account Authentik signs in, not the owner's bootstrap administrator.
    signed_in = list(accounts.filter(id__in=SocialAccount.objects.values("user_id")).distinct()[:2])
    found = signed_in or list(accounts[:2])
    if len(found) > 1:
        raise SystemExit("MU3LAB_ERROR more than one AdventureLog account has this email")
    return found[0] if found else None


def safe(file_name):
    if not re.fullmatch(r"[\w.-]+\.zip", file_name or ""):
        raise SystemExit("MU3LAB_ERROR unexpected file")
    return os.path.join(PASSING, file_name)


if step == "exists":
    print("MU3LAB_OUTPUT exists=" + ("yes" if person() else "no"))
elif step == "export":
    user = person()
    if user is None:
        print("MU3LAB_OUTPUT none=yes")
    else:
        backup = export_account_backup(user)
        os.makedirs(PASSING, exist_ok=True)
        target = f"{secrets.token_hex(8)}.zip"
        with open(safe(target), "wb") as out:
            out.write(backup.content)
        print(f"MU3LAB_OUTPUT zip={target}")
elif step == "import":
    user = person()
    if user is None:
        raise SystemExit("MU3LAB_ERROR NOT_YET they haven't opened AdventureLog yet")
    with open(safe(name), "rb") as upload:
        summary = restore_account_backup(upload, user)
    os.remove(safe(name))
    print("MU3LAB_OUTPUT summary=" + " ".join(f"{key}:{value}" for key, value in (summary or {}).items() if value))
elif step == "delete":
    user = person()
    if user is None:
        print("MU3LAB_OUTPUT none=yes")
    else:
        user.delete()
        print("MU3LAB_OUTPUT deleted=yes")
elif step == "clean":
    target = safe(email)
    if os.path.exists(target):
        os.remove(target)
    print("MU3LAB_OUTPUT cleaned=yes")
else:
    raise SystemExit("MU3LAB_ERROR unknown step")
