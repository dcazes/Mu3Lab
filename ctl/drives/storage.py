"""Shared folders: the drives Mu3Lab can use, the folders on them, and who sees each in Nextcloud.

WHAT: Settings > Storage lists every usable drive and the top-level folders on it
      (on the main drive, those in ``/srv/mu3lab/shared``), the media libraries and
      the backups. An administrator gives each person No access, View or Edit per
      folder. Nextcloud then shows each folder to exactly those people, where the
      files already are: nothing is copied.
WHY:  One place decides where files live and who sees them, on any computer, with
      any number of drives.

How it is enforced:

- Nextcloud sees each drive twice: read-write at ``/mnt/mu3lab-drives/<key>`` and
  read-only at ``/mnt/mu3lab-drives-ro/<key>`` (the media root and the backups the
  same way). People with View get a Nextcloud folder on the read-only copy, so the
  computer itself refuses changes; no Nextcloud setting can undo that. The backups
  are only ever read-only.
- A folder's Nextcloud mount is kept while its access changes (only its list of
  people changes), so share links made from it keep working.
- Every drive in use carries a marker file. A drive that is missing (unplugged, or
  not mounted at start, leaving an empty folder behind) keeps its Nextcloud folders
  but they show as unavailable; nothing is ever written into the empty mount point,
  because only folders *inside* the drive are shared, never the drive's top.
- Files on a drive are given access lists (ACLs) so the desktop login, which owns
  them, and Nextcloud (``www-data``) both read and write, and so do the files either
  side creates later. Mu3Lab runs as the desktop login, so this needs no sudo.
- The backups (Kopia's encrypted repository) are given to the desktop login and made
  read-only for everyone, with Nextcloud's group able to read: neither the desktop nor
  Nextcloud can change or delete them by accident; Kopia runs as root and still can.

Changes run as a worker job (``SERVICE_ID``), and again in the worker's upkeep after
events and hourly, which also notices drives coming and going.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ctl.host import process
from ctl.host.runtime import RuntimePaths
from ctl.store import records

# home only: Settings > Storage manages home's own drives and shared folders; Nextcloud on another machine is told so (reconcile)

SERVICE_ID = "system:storage"
ACTION = "apply"
SCOPE = "storage"
SETTINGS = "folders"  # the record: drives in use, folders' access, media and backups access
ATTENTION = "attention"  # what Home tells administrators, written by the upkeep
MARKER = ".mu3lab-drive"
SHARED = "shared"  # the main drive's shared folders: <runtime root>/shared
MAIN = "main"
LEVELS = ("none", "view", "edit")
# Inside Nextcloud's containers.
DRIVES_RW = "/mnt/mu3lab-drives"
DRIVES_RO = "/mnt/mu3lab-drives-ro"
MEDIA_RW = "/mnt/mu3lab-media"
MEDIA_RO = "/mnt/mu3lab-media-ro"
BACKUPS_RO = "/mnt/mu3lab-backups"
WWW_DATA = 33  # Nextcloud's user and group, the same number inside and outside its container
# Never offered as shared folders: the filesystem's own, and Mu3Lab's backups (shown as Backups).
HIDDEN = frozenset({"lost+found", "mu3lab-backups"})
NAME = re.compile(r"^[^/\x00-\x1f]{1,120}$")
Log = Callable[[str], None]


class StorageError(RuntimeError):
    """A storage change could not be made; the message is safe to show."""


# ---------------------------------------------------------------- settings


def _settings(paths: RuntimePaths) -> dict[str, Any]:
    stored = records.get(SCOPE, SETTINGS, paths)
    return {
        "drives": dict(stored.get("drives") or {}),
        "folders": dict(stored.get("folders") or {}),
        "media": dict(stored.get("media") or {}),
        "backups": dict(stored.get("backups") or {}),
        "seen": list(stored.get("seen") or []),
    }


def _save(settings: dict[str, Any], paths: RuntimePaths) -> None:
    records.put(SCOPE, SETTINGS, settings, paths)


def folder_id(drive: str, name: str) -> str:
    return hashlib.sha256(f"{drive}\x00{name}".encode()).hexdigest()[:16]


def drive_key(drive: str) -> str:
    """The name a drive has inside Nextcloud's containers: ``main``, or its mount point made safe."""
    if drive == MAIN:
        return MAIN
    return re.sub(r"[^a-z0-9]+", "-", drive.lower()).strip("-") or "drive"


def _access(stored: dict[str, Any] | None, default_everyone: str = "none") -> dict[str, Any]:
    stored = stored or {}
    everyone = stored.get("everyone", default_everyone)
    people = {str(name): level for name, level in (stored.get("people") or {}).items() if level in LEVELS}
    return {"everyone": everyone if everyone in LEVELS else default_everyone, "people": people}


def level_for(access: dict[str, Any], username: str) -> str:
    return access["people"].get(username, access["everyone"])


# ---------------------------------------------------------------- drives


def shared_root(drive: str, paths: RuntimePaths) -> Path:
    """Where a drive's shared folders are: the main drive's own folder, or the drive's top."""
    return paths.root / SHARED if drive == MAIN else Path(drive)


def _marker_ok(drive: str, settings: dict[str, Any]) -> bool:
    if drive == MAIN:
        return True
    expected = str((settings["drives"].get(drive) or {}).get("marker") or "")
    try:
        return bool(expected) and (Path(drive) / MARKER).read_text().strip() == expected
    except OSError:
        return False


def drives(paths: RuntimePaths | None = None, run=process.completed) -> list[dict[str, Any]]:
    """The main drive first, then every other usable drive, then drives in use that are missing.

    Drives without Linux permissions (NTFS, exFAT, FAT: Windows drives) are left out.
    """
    from ctl.backup import backup_location as bl

    paths = paths or RuntimePaths()
    settings = _settings(paths)
    devices = bl._block_devices(run)
    data_device = bl._majmin(bl._device(paths.data))
    main = next((item for item in devices if item.get("maj:min") == data_device), {})
    usage = shutil.disk_usage(paths.root if paths.root.exists() else "/")
    result = [
        {
            "id": MAIN,
            "name": "This computer's main drive",
            "detail": str(main.get("disk_model") or "").strip(),
            "mount": str(main.get("mount") or "/"),
            "path": str(shared_root(MAIN, paths)),
            "size_bytes": usage.total,
            "free_bytes": usage.free,
            "state": "ok",
            "problem": "",
            "new": False,
        }
    ]
    seen = {data_device}
    present: set[str] = set()
    for item in sorted(devices, key=lambda entry: entry["mount"]):
        mount = item["mount"]
        if item.get("maj:min") in seen or mount.startswith(("/boot", "/snap", "/var/snap")):
            continue
        seen.add(str(item.get("maj:min")))
        if str(item.get("fstype") or "") not in bl.FILESYSTEMS:
            continue
        problem = ""
        if mount.startswith(("/media/", "/run/media/")):
            problem = (
                "This drive is connected only while someone is signed in to the desktop. Mount it at startup "
                "(for example in /etc/fstab with the nofail option) to share folders from it."
            )
        elif not os.access(mount, os.W_OK):
            problem = f"Mu3Lab can't write there. To allow it, run in a terminal: sudo chown {bl._owner()} {mount}"
        try:
            free = shutil.disk_usage(mount).free
        except OSError:
            free = int(item.get("fsavail") or 0)
        in_use = mount in settings["drives"]
        if in_use and not _marker_ok(mount, settings):
            problem = problem or "Another drive is mounted here: its marker file doesn't match the drive in use."
        present.add(mount)
        result.append(
            {
                "id": mount,
                "name": str(item.get("label") or Path(mount).name or mount),
                "detail": str(item.get("disk_model") or "").strip(),
                "mount": mount,
                "path": mount,
                "size_bytes": int(item.get("size") or 0),
                "free_bytes": free,
                "state": "problem" if problem else "ok",
                "problem": problem,
                "new": mount not in settings["seen"] and not in_use,
            }
        )
    for mount, known in sorted(settings["drives"].items()):
        if mount not in present:
            result.append(
                {
                    "id": mount,
                    "name": str(known.get("name") or Path(mount).name),
                    "detail": "",
                    "mount": mount,
                    "path": mount,
                    "size_bytes": 0,
                    "free_bytes": 0,
                    "state": "missing",
                    "problem": f"{known.get('name') or mount} is not connected. Its folders show as unavailable "
                    "in Nextcloud until it is back.",
                    "new": False,
                }
            )
    return result


def _available(drive: str, settings: dict[str, Any], paths: RuntimePaths) -> bool:
    """The drive is here and is the one in use (its marker matches), or not yet in use but mounted."""
    if drive == MAIN:
        return True
    if not os.path.ismount(drive):
        return False
    return drive not in settings["drives"] or _marker_ok(drive, settings)


def _adopt(drive: str, name: str, settings: dict[str, Any]) -> None:
    """Mark a drive as in use: a marker file names it, so an empty mount point is never mistaken for it."""
    if drive == MAIN or drive in settings["drives"]:
        return
    marker = secrets.token_hex(16)
    try:
        (Path(drive) / MARKER).write_text(marker + "\n")
    except OSError as exc:
        raise StorageError(f"Mu3Lab could not write to {drive}: {exc.strerror or exc}") from exc
    settings["drives"][drive] = {"marker": marker, "name": name, "since": datetime.now(UTC).isoformat()}


# ---------------------------------------------------------------- folders


def _listed(root: Path) -> list[str]:
    try:
        return sorted(
            entry.name
            for entry in root.iterdir()
            if entry.is_dir() and not entry.is_symlink() and not entry.name.startswith(".") and entry.name not in HIDDEN
        )
    except OSError:
        return []


def _media_defaults(paths: RuntimePaths) -> dict[str, str]:
    """Each media library and who saw it before per-person access: everyone, or administrators."""
    from ctl.manifest.catalog import cached

    admins_only = {
        folder.name for app in cached().apps for folder in app.manifest.media if folder.audience == "operators"
    }
    names = sorted({*(_listed(paths.media) if paths.media.is_dir() else []), *_media_elsewhere(paths)})
    return {name: ("admins" if name in admins_only else "everyone") for name in names}


def _media_elsewhere(paths: RuntimePaths) -> dict[str, Any]:
    """Media libraries kept on another machine than home, by folder name: that machine.

    Nextcloud on home shows them through the machine's media share (``ctl.machines.media_share``).
    (Imported here: this module sits below ctl.machines.)
    """
    from ctl.drives import libraries
    from ctl.machines import registry

    found: dict[str, Any] = {}
    for library_id, place in libraries.locations(paths).items():
        if not library_id.startswith("media-"):
            continue
        try:
            machine = registry.get(libraries.record_machine(place, paths), paths)
        except (LookupError, ValueError):
            continue
        if not machine.is_home:
            found[library_id.removeprefix("media-")] = machine
    return found


def _title(name: str) -> str:
    """A media library's folder title in Nextcloud: add-torrents -> Add torrents."""
    return (name[:1].upper() + name[1:]).replace("-", " ")


def _default_access(kind: str, people: list[dict[str, Any]], *, admins_level: str = "edit") -> dict[str, Any]:
    if kind == "everyone":
        return {"everyone": "edit", "people": {}}
    if kind == "admins":
        return {
            "everyone": "none",
            "people": {str(p["username"]): admins_level for p in people if p.get("role") == "admin"},
        }
    return {"everyone": "none", "people": {}}


def folders(people: list[dict[str, Any]], paths: RuntimePaths | None = None) -> list[dict[str, Any]]:
    """Every folder Settings > Storage lists: drives' folders, media libraries, then the backups."""
    from ctl.backup import backup_location

    paths = paths or RuntimePaths()
    settings = _settings(paths)
    result: list[dict[str, Any]] = []
    on_drives: dict[str, list[str]] = {}
    for drive in [MAIN, *sorted(d for d in _drive_mounts(paths) if d != MAIN)]:
        if _available(drive, settings, paths):
            on_drives[drive] = _listed(shared_root(drive, paths))
    # Folders with access set on drives that are missing now still show, as missing.
    for stored in settings["folders"].values():
        drive, name = str(stored.get("drive")), str(stored.get("name"))
        if drive not in on_drives:
            on_drives.setdefault(f"missing:{drive}", []).append(name)
    for key, names in on_drives.items():
        missing = key.startswith("missing:")
        drive = key.removeprefix("missing:")
        for name in names:
            fid = folder_id(drive, name)
            stored = settings["folders"].get(fid) or {}
            result.append(
                {
                    "id": fid,
                    "kind": "folder",
                    "name": name,
                    "drive": drive,
                    "path": str(shared_root(drive, paths) / name),
                    "state": "missing" if missing else "ok",
                    "max_level": "edit",
                    "access": _access(stored.get("access")),
                }
            )
    for name, default in _media_defaults(paths).items():
        stored = settings["media"].get(name)
        result.append(
            {
                "id": f"media-{name}",
                "kind": "media",
                "name": _title(name),
                "drive": MAIN,
                "path": str(paths.media / name),
                "state": "ok",
                "max_level": "edit",
                "access": _access(stored) if stored else _default_access(default, people),
            }
        )
    location = backup_location.folder(paths)
    repository = location / "kopia"
    stored = settings["backups"]
    result.append(
        {
            "id": "backups",
            "kind": "backups",
            "name": "Backups",
            "drive": MAIN if location == paths.backups else str(location.parent),
            "path": str(repository),
            "state": "missing" if backup_location.problem(paths) else "ok",
            "max_level": "view",
            "access": _access(stored) if stored else _default_access("admins", people, admins_level="view"),
        }
    )
    return result


def _drive_mounts(paths: RuntimePaths) -> list[str]:
    """Mount points of usable drives other than the main one, read from the kernel's mount table (cheap).

    The same choice as ``drives`` (which asks lsblk): Linux filesystems, writable here, not the
    main drive, not boot or snap mounts, not drives mounted only for a desktop session.
    """
    from ctl.backup import backup_location as bl

    settings = _settings(paths)
    mounts = set(settings["drives"])
    try:
        data_device = os.stat(paths.data if paths.data.exists() else paths.root.parent).st_dev
    except OSError:
        return sorted(mounts)
    devices = {data_device}
    try:
        lines = Path("/proc/self/mounts").read_text().splitlines()
    except OSError:
        return sorted(mounts)
    for line in lines:
        fields = line.split()
        if len(fields) < 3 or fields[2] not in bl.FILESYSTEMS:
            continue
        mount = fields[1].replace("\\040", " ")
        if mount == "/" or mount.startswith(("/boot", "/snap", "/var/snap", "/media/", "/run/", "/srv/mu3lab")):
            continue
        try:
            device = os.stat(mount).st_dev
        except OSError:
            continue
        if device in devices or not os.access(mount, os.W_OK):
            continue
        devices.add(device)
        mounts.add(mount)
    return sorted(mounts)


def create_folder(drive: str, name: str, paths: RuntimePaths | None = None, run=process.completed) -> str:
    """Make a new top-level shared folder on a drive; returns its id. Nobody has access until given it."""
    paths = paths or RuntimePaths()
    name = name.strip()
    if not NAME.match(name) or name in {".", ".."} or name.startswith(".") or name in HIDDEN:
        raise StorageError("Choose a folder name without slashes that doesn't start with a dot.")
    usable = {item["id"]: item for item in drives(paths, run) if item["state"] == "ok"}
    if drive not in usable:
        raise StorageError("That drive can't be used right now.")
    root = shared_root(drive, paths)
    target = root / name
    if target.exists():
        raise StorageError(f"{name} already exists on that drive.")
    try:
        root.mkdir(mode=0o775, parents=True, exist_ok=True)
        target.mkdir(mode=0o775)
    except OSError as exc:
        raise StorageError(f"The folder could not be made: {exc.strerror or exc}") from exc
    return folder_id(drive, name)


def set_access(
    item_id: str, everyone: str, people_levels: dict[str, str], people: list[dict[str, Any]], paths: RuntimePaths
) -> None:
    """Save who sees one folder. Levels above a folder's maximum (the backups: View) are lowered."""
    settings = _settings(paths)
    known = {str(p["username"]) for p in people}
    listed = {item["id"]: item for item in folders(people, paths)}
    item = listed.get(item_id)
    if not item:
        raise StorageError("That folder is no longer there.")
    cap = item["max_level"]

    def capped(level: str) -> str:
        if level not in LEVELS:
            raise StorageError("Choose No access, View or Edit.")
        return "view" if cap == "view" and level == "edit" else level

    access: dict[str, Any] = {
        "everyone": capped(everyone),
        "people": {name: capped(level) for name, level in people_levels.items() if name in known},
    }
    if item["kind"] == "folder":
        if item["state"] != "ok":
            raise StorageError("That folder's drive is not connected.")
        if any(level != "none" for level in [access["everyone"], *access["people"].values()]):
            name = next((d["name"] for d in drives(paths) if d["id"] == item["drive"]), item["drive"])
            _adopt(item["drive"], name, settings)
        stored = settings["folders"].get(item_id) or {}
        settings["folders"][item_id] = {**stored, "drive": item["drive"], "name": item["name"], "access": access}
    elif item["kind"] == "media":
        settings["media"][item["path"].rsplit("/", 1)[-1]] = access
    else:
        settings["backups"] = access
    _save(settings, paths)


def set_person(username: str, levels: dict[str, str], people: list[dict[str, Any]], paths: RuntimePaths) -> None:
    """Save one person's level for several folders at once (Settings > People)."""
    listed = {item["id"]: item for item in folders(people, paths)}
    for item_id, level in levels.items():
        item = listed.get(item_id)
        if not item:
            continue
        access = item["access"]
        set_access(item_id, access["everyone"], {**access["people"], username: level}, people, paths)


def mark_seen(paths: RuntimePaths | None = None, run=process.completed) -> None:
    """The administrator saw the drives list: drives found until now are no longer "new"."""
    paths = paths or RuntimePaths()
    settings = _settings(paths)
    settings["seen"] = sorted({*settings["seen"], *(d["id"] for d in drives(paths, run) if d["id"] != MAIN)})
    _save(settings, paths)
    attention = records.get(SCOPE, ATTENTION, paths)
    records.put(
        SCOPE, ATTENTION, {"items": [i for i in attention.get("items") or [] if i["key"] != "new-drive"]}, paths
    )


# ---------------------------------------------------------------- what Nextcloud gets


def _drives_in_use(settings: dict[str, Any]) -> list[str]:
    used = {str(stored.get("drive")) for stored in settings["folders"].values()}
    return sorted(used)


def _nextcloud_elsewhere(paths: RuntimePaths):
    """The machine Nextcloud runs on when it isn't home, else None. (Imported here: this module sits below ctl.machines.)"""
    from ctl.machines import registry

    try:
        machine = registry.machine_of(_nextcloud().id, paths)
    except (LookupError, ValueError):
        return None
    return None if machine.is_home else machine


def nextcloud_volumes(paths: RuntimePaths | None = None) -> list[str]:
    """Nextcloud's extra mounts: each drive in use twice (read-write, read-only), media read-only, backups.

    Nextcloud on another machine gets only its media root: the drives, shared folders and backups
    below are home's, and don't exist there.

    A drive that is missing still gets its mounts: its mount point is an empty folder then, and its
    shared folders (always inside it) don't exist, so Nextcloud shows them as unavailable. Live
    (``rslave``) mounts let a drive that comes back appear without a restart where Linux allows.
    """
    from ctl.backup import backup_location

    paths = paths or RuntimePaths()
    settings = _settings(paths)
    volumes = [f"{paths.media}:{MEDIA_RO}:ro"]
    if _nextcloud_elsewhere(paths):
        return volumes
    for drive in _drives_in_use(settings):
        source = shared_root(drive, paths)
        if drive != MAIN and not Path(drive).is_dir():
            continue  # never let Docker create a missing mount point as root
        if drive == MAIN:
            source.mkdir(mode=0o775, parents=True, exist_ok=True)
        key = drive_key(drive)
        volumes.append(f"{source}:{DRIVES_RW}/{key}:rslave")
        volumes.append(f"{source}:{DRIVES_RO}/{key}:ro,rslave")
    repository = backup_location.folder(paths) / "kopia"
    if not backup_location.problem(paths) and repository.is_dir():
        volumes.append(f"{repository}:{BACKUPS_RO}:ro")
    return volumes


def nextcloud_spec(people: list[dict[str, Any]], paths: RuntimePaths | None = None) -> list[dict[str, Any]]:
    """Every Nextcloud folder Mu3Lab manages: title, folder inside the container, who sees it.

    ``users`` None means everyone (Nextcloud's own meaning of a mount with no applicable users).
    ``present`` False keeps an existing folder (and its share links) without creating it.
    ``media`` marks a media library, which Nextcloud has to own (www-data) to write.
    """
    paths = paths or RuntimePaths()
    settings = _settings(paths)
    usernames = [str(p["username"]) for p in people if p.get("active", True)]
    # Libraries on another machine reach Nextcloud on home through that machine's media share.
    far = {} if _nextcloud_elsewhere(paths) else _media_elsewhere(paths)
    spec: list[dict[str, Any]] = []
    for item in folders(people, paths):
        access = item["access"]
        uniform = not access["people"]
        if item["kind"] == "folder":
            if item["id"] not in settings["folders"]:
                continue
            key = drive_key(item["drive"])
            rw, ro = f"{DRIVES_RW}/{key}/{item['name']}", f"{DRIVES_RO}/{key}/{item['name']}"
            present = item["state"] == "ok"
        elif item["kind"] == "media":
            name = item["path"].rsplit("/", 1)[-1]
            rw, ro, present = f"{MEDIA_RW}/{name}", f"{MEDIA_RO}/{name}", True
            if machine := far.get(name):
                from ctl.machines import media_share

                sftp = {**media_share.connection(machine, paths), "root": f"/{name}"}
                rw, ro = f"sftp://{sftp['host']}/{name}", f"sftp://{sftp['host']}/{name}#ro"
        else:
            rw, ro, present = "", BACKUPS_RO, item["state"] == "ok"
        for level, folder in (("edit", rw), ("view", ro)):
            if not folder:
                continue
            users: list[str] | None
            if uniform:
                users = None if access["everyone"] == level else []
            else:
                users = [name for name in usernames if level_for(access, name) == level]
            entry = {
                "title": item["name"],
                "dir": folder,
                "users": users,
                "present": present,
                "media": item["kind"] == "media" and level == "edit",
            }
            if folder.startswith("sftp://"):
                entry["sftp"] = {**sftp, "readonly": level == "view"}
            spec.append(entry)
    return spec


# ---------------------------------------------------------------- permissions


def _acl(folder: Path, log: Log, run=subprocess.run) -> bool:
    """Let the desktop login and Nextcloud both read and write the folder, now and for new files.

    Only files the desktop login owns can be given ACLs by it; others are counted and left alone.
    """
    tool = shutil.which("setfacl")
    if not tool:
        log("The 'acl' package is missing (setfacl), so Nextcloud may not be able to write to shared folders.")
        return False
    me = os.getuid()
    # Default entries (d:) are inherited by every file and folder made inside later, by either side.
    spec = f"u:{me}:rwX,u:{WWW_DATA}:rwX,d:u:{me}:rwX,d:u:{WWW_DATA}:rwX,d:m::rwx"
    result = run([tool, "-R", "-m", spec, str(folder)], capture_output=True, text=True, timeout=1800)
    if result.returncode:
        refused = sum(1 for line in (result.stderr or "").splitlines() if "Operation not permitted" in line)
        if refused:
            log(f"{folder}: {refused} item(s) belong to another user and were left as they are.")
        else:
            log(f"{folder}: access could not be set: {(result.stderr or '').strip()[-300:]}")
        return refused > 0  # partly done is as done as it can be without root
    return True


def _backups_readable(paths: RuntimePaths, log: Log) -> bool:
    """Give the backups to the desktop login, read-only, readable by Nextcloud's group (Kopia, root, still writes).

    Only the files that aren't yet. False when they could not be made readable.
    """
    from ctl.backup import backup_location

    if backup_location.problem(paths):
        return False
    repository = backup_location.folder(paths) / "kopia"
    if not repository.is_dir():
        return False
    me = os.getuid()
    script = (
        f"find /repo \\( ! -user {me} -o ! -group {WWW_DATA} \\) -exec chown {me}:{WWW_DATA} {{}} + "
        "&& find /repo -type d ! -perm 0550 -exec chmod 0550 {} + "
        "&& find /repo -type f ! -perm 0440 -exec chmod 0440 {} +"
    )
    try:
        backup_location._root_shell(script, [(repository, "/repo", False)], log, timeout=900)
    except backup_location.MoveError as exc:
        log(f"The backups could not be made readable: {exc}")
        return False
    return True


# ---------------------------------------------------------------- applying


def _nextcloud():
    from ctl.catalog.platform_apps import by_capability

    return by_capability("files_calendar")


def _running(service_id: str, paths: RuntimePaths) -> bool:
    from ctl.store.control_state import ControlState

    state = ControlState.runtime(paths)
    installation = state.installation(service_id) if state else None
    return bool(installation and installation["state"] == "running")


def _people_for(paths: RuntimePaths) -> list[dict[str, Any]]:
    from ctl.household import people

    return people.people_for_upkeep()


def attention(paths: RuntimePaths | None = None) -> list[dict[str, str]]:
    """What Home shows administrators: a new drive to set up, a drive in use that is missing."""
    paths = paths or RuntimePaths()
    return list(records.get(SCOPE, ATTENTION, paths).get("items") or [])


def _note_attention(found: list[dict[str, Any]], paths: RuntimePaths) -> None:
    items = [
        {"key": "new-drive", "message": f"A new drive, {d['name']}, was found. Choose what to share from it."}
        for d in found
        if d.get("new") and d["state"] == "ok"
    ][:1]
    items += [{"key": f"drive-missing|{d['id']}", "message": d["problem"]} for d in found if d["state"] == "missing"]
    records.put(SCOPE, ATTENTION, {"items": items}, paths)


def _script(root: Path, service_id: str) -> str:
    return (root / "apps" / service_id / "scripts" / "shared.sh").read_text(encoding="utf-8")


def reconcile(root: Path, log: Log, paths: RuntimePaths | None = None, store=None, *, changed: bool = False) -> str:
    """Bring disk access and Nextcloud's folders in line with the settings. Returns a sentence for a job.

    ``changed``: an administrator just changed something (the Settings job), so nothing waits.
    """
    from ctl.backup import backup_location, second_copy
    from ctl.catalog.registry import load
    from ctl.engine.compose import Compose
    from ctl.engine.runtime import render_service

    paths = paths or RuntimePaths()
    settings = _settings(paths)
    found = drives(paths)
    _note_attention(found, paths)
    people = _people_for(paths)
    # Disk access first, so Nextcloud can use a folder the moment it appears there.
    opened = False
    for stored in settings["folders"].values():
        drive = str(stored.get("drive"))
        if stored.get("acl_done") or not _available(drive, settings, paths):
            continue
        folder = shared_root(drive, paths) / str(stored.get("name"))
        if folder.is_dir() and _acl(folder, log):
            stored["acl_done"] = True
            opened = True
    if opened:
        _save(settings, paths)
    # Kopia writes new files as root with no access for others, so this runs again after each backup,
    # when the backups moved, and after a change here.
    backups = next(item for item in folders(people, paths) if item["kind"] == "backups")
    shown = any(level != "none" for level in [backups["access"]["everyone"], *backups["access"]["people"].values()])
    done = {"backup": second_copy.newest_backup(paths), "folder": str(backup_location.folder(paths))}
    if shown and (changed or records.get(SCOPE, "backups-readable", paths) != done) and _backups_readable(paths, log):
        records.put(SCOPE, "backups-readable", done, paths)
    try:
        service = load().get(_nextcloud().id)
    except Exception:
        return "Nextcloud isn't installed; folders are ready for it."
    project = paths.projects / service.id
    option = project / "docker-compose.option-drives.yml"
    if not (project / "docker-compose.yml").is_file():
        return "Nextcloud isn't installed; folders are ready for it."
    if machine := _nextcloud_elsewhere(paths):
        return (
            f"Nextcloud runs on {machine.name}, and the folders here are on this computer, so they aren't shown in it."
        )
    before = option.read_text() if option.is_file() else ""
    render_service(service, root, copy_files=False)
    after = option.read_text() if option.is_file() else ""
    if not _running(service.id, paths):
        return "Nextcloud is stopped; it shows the folders when it starts."
    if before != after or not _sees_drives(service, project, settings, paths, log):
        if store is not None:
            _restart(store, service, log)
            return "Nextcloud restarts to reach the drives, then shows the folders."
        return "Nextcloud needs a restart to reach a drive; it happens with the next storage change."
    compose = Compose(project)
    if _media_elsewhere(paths):
        from ctl.machines import media_share

        media_share.reconcile(log, paths)  # the shares Nextcloud's SFTP folders sign in to
    spec = nextcloud_spec(people, paths)
    result = compose.run_script(
        "app", ["sh", "-s", "--"], _script(root, service.id), log, args=[json.dumps(spec)], timeout=600
    )
    if not result.ok or "MU3LAB_SHARED_OK" not in result.raw:
        raise StorageError(f"Nextcloud's folders could not be updated. {result.error}".strip())
    views = sum(1 for entry in spec if entry["present"] and entry["users"] != [])
    return f"Nextcloud's shared folders are up to date ({views} folder view(s))."


def _sees_drives(service, project: Path, settings: dict[str, Any], paths: RuntimePaths, log: Log) -> bool:
    """Nextcloud's container sees each connected drive's marker; False means it needs a restart to."""
    from ctl.host import actions

    checks = []
    for drive in _drives_in_use(settings):
        if drive == MAIN or not _marker_ok(drive, settings):
            continue
        checks.append(f"test -f {DRIVES_RW}/{drive_key(drive)}/{MARKER}")
    if not checks:
        return True
    rc, _output = actions.compose_exec(project, "app", ["sh", "-c", " && ".join(checks)], lambda _l: None, timeout=60)
    return rc == 0


def _restart(store, service, log: Log) -> None:
    """Ask the worker to restart Nextcloud (its usual Restart), unless that is already waiting or ran lately."""
    recent = store.jobs_for_service(service.id, limit=3)
    now = datetime.now(UTC)
    for job in recent:
        if job.get("action") != "restart":
            continue
        if job.get("state") in {"queued", "running"}:
            return
        created = str(job.get("created_at") or "")
        try:
            if created and (now - datetime.fromisoformat(created.replace("Z", "+00:00"))).total_seconds() < 900:
                return
        except ValueError:
            pass
    store.create(
        kind="lifecycle",
        service_id=service.id,
        action="restart",
        actor="mu3lab",
        actor_subject="mu3lab",
        namespace="system.storage",
        request={},
        params={},
        detail="Restarting Nextcloud so it can reach the shared drives.",
    )
    log("Nextcloud will restart to reach the shared drives.")


def execute_claimed(store, job: dict, worker_id: str, root: Path) -> None:
    """The job Settings > Storage starts after a change."""
    from ctl.tasks.jobs import redact

    job_id = str(job["id"])
    actor = str(job.get("actor") or worker_id)
    store.transition(job_id, "running", actor=actor, detail="Updating shared folders.", step_id="storage")
    try:
        detail = reconcile(root, lambda line: store.append_event(job_id, "log", line), store=store, changed=True)
    except Exception as exc:  # shown on the page; the hourly upkeep tries again
        store.transition(job_id, "failed", actor=actor, detail=redact(str(exc)), error_code="storage_failed")
        return
    store.transition(job_id, "succeeded", actor=actor, detail=detail, step_id="complete")
