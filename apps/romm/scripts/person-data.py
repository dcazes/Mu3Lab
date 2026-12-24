# One person's RomM for leaving for good (apps/romm/hooks.py), Python on stdin in the RomM container.
# The games are the household's; a person's own are their saves, save states and screenshots (files
# in assets/users/<their folder>), and their notes, ratings, play status, collections and filters.
#   exists <email>          exists=yes|no
#   export <email>          a tar with meta.json and their asset folder, in assets/mu3lab-exports
#   import <email> <name>   puts that tar back on their new account (a repeat adds nothing)
#   delete <email>          deletes their account and their asset folder
#   clean <name>            removes assets/mu3lab-exports/<name>
import io
import json
import os
import re
import secrets
import shutil
import sys
import tarfile
from datetime import date, datetime

sys.path.insert(0, "/backend")
os.chdir("/backend")

from handler.database.base_handler import sync_engine  # noqa: E402
from sqlalchemy import MetaData, func, select  # noqa: E402

ASSETS = "/romm/assets"
PASSING = os.path.join(ASSETS, "mu3lab-exports")
# Rows of theirs, by user_id; those with files keep them under file_path in their asset folder.
PER_ROM = ("rom_user", "rom_notes", "saves", "states", "screenshots")
FILES = ("saves", "states", "screenshots")
step, email, name = [*sys.argv[1:], "", "", ""][:3]
meta = MetaData()
meta.reflect(
    bind=sync_engine,
    only=["users", "roms", "platforms", "collections", "collections_roms", "smart_collections", *PER_ROM],
)
T = meta.tables


def folder(user_id):
    return os.path.join("users", f"User:{user_id}".encode().hex())


def safe(file_name):
    if not re.fullmatch(r"[\w.-]+\.tar", file_name or ""):
        raise SystemExit("MU3LAB_ERROR unexpected file")
    return os.path.join(PASSING, file_name)


def landing(root, member):
    """Where an archive's file goes in the person's folder; None when it isn't a file of theirs or would leave it."""
    root = os.path.realpath(root)
    target = os.path.realpath(os.path.join(root, member.removeprefix("files/")))
    return target if member.startswith("files/") and target.startswith(root + os.sep) else None


def plain(row):
    out = {}
    for key, value in dict(row).items():
        out[key] = value.isoformat() if isinstance(value, datetime | date) else value
    return out


def back(table, row):
    """A row as read from meta.json, ready to insert: dates as dates again, no id."""
    out = {}
    for column in T[table].columns:
        if column.name == "id" or column.name not in row:
            continue
        value = row[column.name]
        if isinstance(value, str) and column.type.python_type in (datetime, date):
            value = datetime.fromisoformat(value)
        out[column.name] = value
    return out


with sync_engine.begin() as db:
    users = T["users"]
    user = (
        db.execute(
            select(users).where(
                (func.lower(users.c.email) == email.strip().lower()) | (users.c.username == email.strip())
            )
        )
        .mappings()
        .first()
    )
    roms = T["roms"]
    keys = {
        row.id: f"{row.fs_slug}/{row.fs_name}"
        for row in db.execute(
            select(roms.c.id, roms.c.fs_name, T["platforms"].c.fs_slug).join(
                T["platforms"], roms.c.platform_id == T["platforms"].c.id
            )
        )
    }
    if step == "exists":
        print("MU3LAB_OUTPUT exists=" + ("yes" if user else "no"))
    elif step == "export":
        if user is None:
            print("MU3LAB_OUTPUT none=yes")
            raise SystemExit(0)
        data = {"folder": folder(user["id"])}
        for table in PER_ROM:
            rows = db.execute(select(T[table]).where(T[table].c.user_id == user["id"])).mappings().all()
            data[table] = [plain(row) | {"rom_key": keys.get(row["rom_id"], "")} for row in rows]
        collections = (
            db.execute(select(T["collections"]).where(T["collections"].c.user_id == user["id"])).mappings().all()
        )
        inside = T["collections_roms"]
        data["collections"] = [
            plain(row)
            | {
                "rom_keys": [
                    keys.get(item.rom_id, "")
                    for item in db.execute(select(inside.c.rom_id).where(inside.c.collection_id == row["id"]))
                ]
            }
            for row in collections
        ]
        data["smart_collections"] = [
            plain(row)
            for row in db.execute(
                select(T["smart_collections"]).where(T["smart_collections"].c.user_id == user["id"])
            ).mappings()
        ]
        os.makedirs(PASSING, exist_ok=True)
        target = f"{secrets.token_hex(8)}.tar"
        with tarfile.open(safe(target), "w") as tar:
            raw = json.dumps(data, default=str).encode()
            info = tarfile.TarInfo("meta.json")
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
            if os.path.isdir(os.path.join(ASSETS, data["folder"])):
                tar.add(os.path.join(ASSETS, data["folder"]), arcname="files")
        print(f"MU3LAB_OUTPUT tar={target}")
        print(f"MU3LAB_OUTPUT count={sum(len(data[table]) for table in FILES)}")
    elif step == "import":
        if user is None:
            raise SystemExit("MU3LAB_ERROR NOT_YET they haven't opened RomM yet")
        ids = {key: rom_id for rom_id, key in keys.items()}
        mine = folder(user["id"])
        with tarfile.open(safe(name)) as tar:
            data = json.loads(tar.extractfile("meta.json").read())
            for member in tar.getmembers():
                target = landing(os.path.join(ASSETS, mine), member.name) if member.isfile() else None
                if target is None or os.path.exists(target):  # there already: put back by an earlier try
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with tar.extractfile(member) as source, open(target, "wb") as out:
                    shutil.copyfileobj(source, out)
        for table in PER_ROM:
            for row in data.get(table) or []:
                rom_id = ids.get(row.get("rom_key"))
                if rom_id is None:
                    continue  # the game is no longer in the library
                values = back(table, row) | {"user_id": user["id"], "rom_id": rom_id}
                if "file_path" in values:
                    values["file_path"] = values["file_path"].replace(data["folder"], mine, 1)
                same = T[table].c.rom_id == rom_id
                if table == "rom_notes":
                    same &= T[table].c.title == values["title"]
                elif table in FILES:
                    same &= (T[table].c.file_name == values["file_name"]) & (
                        T[table].c.file_path == values["file_path"]
                    )
                if db.execute(select(T[table].c.id).where(T[table].c.user_id == user["id"], same)).first():
                    continue
                db.execute(T[table].insert().values(**values))
        have = {
            row.name
            for row in db.execute(select(T["collections"].c.name).where(T["collections"].c.user_id == user["id"]))
        }
        for row in data.get("collections") or []:
            if row["name"] in have:
                continue
            made = db.execute(T["collections"].insert().values(**(back("collections", row) | {"user_id": user["id"]})))
            for key in row.get("rom_keys") or []:
                if key in ids:
                    db.execute(
                        T["collections_roms"]
                        .insert()
                        .values(collection_id=made.inserted_primary_key[0], rom_id=ids[key])
                    )
        smart = {
            row.name
            for row in db.execute(
                select(T["smart_collections"].c.name).where(T["smart_collections"].c.user_id == user["id"])
            )
        }
        for row in data.get("smart_collections") or []:
            if row["name"] not in smart:
                db.execute(
                    T["smart_collections"].insert().values(**(back("smart_collections", row) | {"user_id": user["id"]}))
                )
        os.remove(safe(name))
        total = sum(
            db.execute(select(func.count()).select_from(T[table]).where(T[table].c.user_id == user["id"])).scalar()
            for table in FILES
        )
        print(f"MU3LAB_OUTPUT count={total}")
    elif step == "delete":
        if user is None:
            print("MU3LAB_OUTPUT none=yes")
            raise SystemExit(0)
        # Their rows go with the account (ON DELETE CASCADE); their files are removed here.
        db.execute(users.delete().where(users.c.id == user["id"]))
        shutil.rmtree(os.path.join(ASSETS, folder(user["id"])), ignore_errors=True)
        print("MU3LAB_OUTPUT deleted=yes")
    elif step == "clean":
        target = safe(email)
        if os.path.exists(target):
            os.remove(target)
        print("MU3LAB_OUTPUT cleaned=yes")
    else:
        raise SystemExit("MU3LAB_ERROR unknown step")
