"""Leaving for good, and coming back: export everything someone keeps in Mu3Lab, delete it, and
bring them back from that export.

WHAT: An administrator exports a person's data (each app's own part, and Mu3Lab's own settings
      for them) into one folder in the exports place, then deletes the person and all of it.
      "Bring back" re-adds them from an export (same name, email and role, with an invitation);
      once they have an account in each app again (most apps make one the first time it is
      opened), that app's part goes back in.
WHY:  Deleting someone is only safe when it can be undone, and photos above all must survive it.

How:

- Each app says what one person keeps in it (``AppHooks.person_data``) and does its own export,
  delete and restore (``export_person``, ``delete_person``, ``restore_person``); what the household
  keeps together (``shared_data``) stays.
- The exports place is a ``mu3lab-exports`` folder on the backups' drive (the storage drive, where
  there is room), else beside Mu3Lab's own folders. Each export is a folder with ``export.json``
  (who, when, and how each app's part went) and one folder per app; it is downloaded as a zip made
  on the fly, so nothing is stored twice.
- Exporting, deleting and the first restore are worker jobs (``SERVICE_ID``); a restore that waits
  for someone to open an app is tried again by the worker's upkeep (``upkeep``).
- Passwords are the exception: a vault is locked with its owner's own master password, so no
  server can export it. The export says so, and the administrator asks the person first.
"""

from __future__ import annotations

import json
import re
import shutil
import time
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ctl.alerts import checks as alerts
from ctl.backup import backup_location
from ctl.engine.compose import Compose
from ctl.engine.hooks import AppHooks, HookContext, NotYet, load_app_hooks
from ctl.host.compute import app_mode
from ctl.host.runtime import RuntimePaths
from ctl.household import people
from ctl.machines import registry as machine_registry
from ctl.manifest.catalog import App, cached
from ctl.store import records
from ctl.tasks.jobs import JobStore, job_params, redact

SERVICE_ID = "system:departures"
ACTIONS = ("export", "delete", "restore")
FOLDER = "mu3lab-exports"
MANIFEST = "export.json"
OWN = "mu3lab"  # Mu3Lab's own settings for the person: one more folder in the export
SCOPE = "departures"
PENDING = "pending"  # people brought back whose apps still wait for them (records)
DELETING = "deleting"  # people deleted while an app's machine was off: that part waits for it
EXPORT_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-z0-9._-]{1,150}$")
# Records that are about the household or the machine, never one person's, even under their id.
NOT_PERSONAL = frozenset({SCOPE})


class DepartureError(RuntimeError):
    """Something that can't be done; the message is safe to show."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def place(paths: RuntimePaths | None = None) -> Path:
    """Where exports are kept: the backups' drive when it is another drive, else Mu3Lab's own folder."""
    paths = paths or RuntimePaths()
    drive = backup_location.drive(paths)
    return Path(drive["mount"]) / FOLDER if drive else paths.runtime / "exports"


def _folder(export_id: str, paths: RuntimePaths) -> Path:
    if not EXPORT_ID.match(export_id or ""):
        raise DepartureError("That export doesn't exist.")
    folder = place(paths) / export_id
    if not (folder / MANIFEST).is_file():
        raise DepartureError("That export doesn't exist.")
    return folder


def _read(folder: Path) -> dict[str, Any]:
    return json.loads((folder / MANIFEST).read_text())


def _write(folder: Path, manifest: dict[str, Any]) -> None:
    temporary = folder / f".{MANIFEST}.tmp"
    temporary.write_text(json.dumps(manifest, indent=2))
    temporary.replace(folder / MANIFEST)


def _state(manifest: dict[str, Any]) -> str:
    """How an export went, as a whole: running, complete (every part) or partial."""
    parts = manifest.get("apps") or {}
    if manifest.get("finished_at") is None:
        return "running"
    return "complete" if all(part.get("state") == "done" for part in parts.values()) else "partial"


def _size(folder: Path) -> int:
    return sum(item.stat().st_size for item in folder.rglob("*") if item.is_file() and not item.is_symlink())


def exports(paths: RuntimePaths | None = None) -> list[dict[str, Any]]:
    """Every export, newest first, as the dashboard lists them."""
    paths = paths or RuntimePaths()
    root = place(paths)
    found = []
    for folder in sorted(root.iterdir() if root.is_dir() else [], reverse=True):
        if not EXPORT_ID.match(folder.name) or not (folder / MANIFEST).is_file():
            continue
        try:
            manifest = _read(folder)
        except (OSError, ValueError):
            continue
        found.append(
            {
                "id": folder.name,
                "person": manifest.get("person") or {},
                "created_at": manifest.get("created_at") or "",
                "state": _state(manifest),
                "size": int(manifest.get("size") or 0),
                "deleted_at": manifest.get("deleted_at") or "",
                "restored_at": manifest.get("restored_at") or "",
                "apps": [{"app": key, **value} for key, value in (manifest.get("apps") or {}).items()],
                "passwords": manifest.get("passwords") or "",
            }
        )
    return found


# ---------------------------------------------------------------- the apps


def _installed(app: App, paths: RuntimePaths) -> bool:
    return app.manifest.tier != "optional" or (paths.projects / app.id / "docker-compose.yml").is_file()


def _apps(paths: RuntimePaths) -> list[tuple[App, AppHooks]]:
    found = []
    for app in cached().apps:
        if not _installed(app, paths):
            continue
        try:
            hooks = load_app_hooks(app)
        except ImportError:
            continue
        found.append((app, hooks))
    return found


def overview(paths: RuntimePaths | None = None) -> dict[str, Any]:
    """What leaving for good covers here: each installed app's part, what stays, and passwords."""
    paths = paths or RuntimePaths()
    kept, shared, uncovered, passwords = [], [], [], ""
    for app, hooks in _apps(paths):
        if _has_accounts(app) and not (hooks.person_data or hooks.shared_data or hooks.locked_data):
            uncovered.append({"app": app.id, "name": app.manifest.name, "what": "Their account and what is in it"})
        if hooks.person_data:
            kept.append({"app": app.id, "name": app.manifest.name, "what": hooks.person_data})
        if hooks.shared_data:
            shared.append({"app": app.id, "name": app.manifest.name, "what": hooks.shared_data})
        if hooks.locked_data:
            passwords = hooks.locked_data
    return {
        "exported": kept,
        "shared": shared,
        "uncovered": uncovered,
        "passwords": passwords,
        "place": str(place(paths)),
    }


def _has_accounts(app: App) -> bool:
    """Whether people each have their own account in the app (signed in by Authentik, or their own logins)."""
    method = app.manifest.sign_in.method
    rules = {rule.rule for rule in app.manifest.rules}
    return method in ("oidc", "trusted_header") or "per_person_logins" in rules


def _context(app: App, log, paths: RuntimePaths) -> HookContext:
    try:
        machine = machine_registry.machine_of(app.id, paths)
    except LookupError:  # no machines recorded yet: everything runs here
        machine = None
    # An app on another machine is reached there (its scripts run on it, its address is linked here,
    # its files are carried by ctl/drives/carry), so long as that machine is on.
    if machine is not None and not machine.is_home and machine.state != "on":
        state = machine.state.replace("_", " ")
        raise RuntimeError(f"{app.manifest.name} runs on {machine.name}, which is {state}. Turn it on, then try again.")
    project = paths.projects / app.id
    compose = Compose(
        project, gpu_mode=app_mode(project, app.manifest.service.uses_gpu, machine_registry.card_of(app.id, paths))
    )
    return HookContext(app, project, compose, log, lambda name, detail: log(f"{name}: {detail}"))


def _person(username: str) -> dict[str, Any]:
    found = next((item for item in people.list_people() if item["username"] == username), None)
    if found is None:
        raise DepartureError("That person is not part of this Mu3Lab.")
    return found


def _hook_person(person: dict[str, Any]) -> dict[str, str]:
    return {
        "uid": str(person.get("uid") or ""),
        "username": str(person.get("username") or ""),
        "email": str(person.get("email") or ""),
        "name": str(person.get("name") or person.get("username") or ""),
    }


# ---------------------------------------------------------------- Mu3Lab's own part


def _export_own(uid: str, folder: Path) -> str:
    kept = [{"scope": scope, "value": value} for scope, value in records.of(uid) if scope not in NOT_PERSONAL]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "records.json").write_text(json.dumps(kept, indent=2))
    return f"{len(kept)} of Mu3Lab's own settings (boards, look, quotes, automations)."


def _delete_own(uid: str) -> None:
    for scope, _value in records.of(uid):
        if scope not in NOT_PERSONAL:
            records.delete(scope, uid)


def _restore_own(uid: str, folder: Path) -> str:
    path = folder / "records.json"
    kept = json.loads(path.read_text()) if path.is_file() else []
    for item in kept:
        scope = str(item.get("scope") or "")
        if scope and scope not in NOT_PERSONAL and isinstance(item.get("value"), dict):
            records.put(scope, uid, item["value"])
    return f"{len(kept)} of Mu3Lab's own settings are back."


# ---------------------------------------------------------------- jobs


def start(
    store: JobStore,
    action: str,
    actor: dict[str, str],
    *,
    username: str = "",
    export_id: str = "",
    accept_missing: bool = False,
    paths: RuntimePaths | None = None,
) -> dict[str, Any]:
    """Queue an export (of ``username``) or a delete (of ``username``, from ``export_id``)."""
    paths = paths or RuntimePaths()
    if action not in ("export", "delete"):
        raise DepartureError("Unsupported change.")
    person = _person(username)
    if action == "delete":
        if person.get("active"):
            raise DepartureError("Remove them from the household first.")
        manifest = _read(_folder(export_id, paths))
        if (manifest.get("person") or {}).get("uid") != person["uid"]:
            raise DepartureError("That export is someone else's.")
        state = _state(manifest)
        if state == "running":
            raise DepartureError("Their export is still being made.")
        if state == "partial" and not accept_missing:
            raise DepartureError("Part of their export didn't finish. Export them again, or confirm deleting anyway.")
    params = {"action": action, "username": username, "uid": str(person["uid"]), "export": export_id}
    what = f"Exporting {person['name']}'s data." if action == "export" else f"Deleting {person['name']} for good."
    return store.create(
        kind="lifecycle",
        service_id=SERVICE_ID,
        action=action,
        actor=actor.get("username", ""),
        actor_subject=actor.get("uid", ""),
        namespace=f"departures.{action}",
        request=params,
        params=params,
        detail=what,
    )


def export(username: str, log, paths: RuntimePaths | None = None) -> tuple[str, str]:
    """Write everything ``username`` keeps into a new export; returns (its id, a sentence)."""
    paths = paths or RuntimePaths()
    person = _person(username)
    root = place(paths)
    root.mkdir(parents=True, exist_ok=True)
    export_id = f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{username.lower()}"
    folder = root / export_id
    folder.mkdir()
    manifest: dict[str, Any] = {
        "version": 1,
        "person": {key: person.get(key, "") for key in ("uid", "username", "name", "email", "role")},
        "created_at": _now(),
        "finished_at": None,
        "apps": {},
    }
    _write(folder, manifest)
    who = _hook_person(person)
    manifest["apps"][OWN] = {"name": "Mu3Lab", "state": "done", "detail": _export_own(who["uid"], folder / OWN)}
    for app, hooks in _apps(paths):
        if hooks.locked_data:
            manifest["passwords"] = hooks.locked_data
        if not hooks.person_data:
            continue
        log(f"{app.manifest.name}: exporting.")
        try:
            done = hooks.export_person(_context(app, log, paths), who, folder / app.id)
            manifest["apps"][app.id] = {"name": app.manifest.name, "state": "done", "detail": done}
        except (RuntimeError, OSError) as exc:
            manifest["apps"][app.id] = {"name": app.manifest.name, "state": "failed", "detail": redact(str(exc))}
        log(f"{app.manifest.name}: {manifest['apps'][app.id]['detail']}")
        _write(folder, manifest)
    manifest["finished_at"] = _now()
    manifest["size"] = _size(folder)
    _write(folder, manifest)
    failed = [part["name"] for part in manifest["apps"].values() if part["state"] != "done"]
    summary = (
        f"Everything of {person['name']}'s is exported."
        if not failed
        else f"{person['name']}'s export is missing {', '.join(failed)}."
    )
    return export_id, summary


def delete(username: str, export_id: str, log, paths: RuntimePaths | None = None) -> str:
    """Delete ``username`` and everything they keep, once ``export_id`` holds their data."""
    paths = paths or RuntimePaths()
    folder = _folder(export_id, paths)
    manifest = _read(folder)
    person = _person(username)
    who = _hook_person(person)
    failed, later = [], []
    for app, hooks in _apps(paths):
        if not hooks.person_data:
            continue
        if _away(app, paths):
            # Its machine is off: this part is finished by the upkeep once it is back (``upkeep``).
            later.append(app)
            log(f"{app.manifest.name}: its machine is off; deleted once it is back.")
            continue
        log(f"{app.manifest.name}: deleting.")
        try:
            log(f"{app.manifest.name}: {hooks.delete_person(_context(app, log, paths), who)}")
        except (RuntimeError, OSError) as exc:
            failed.append(app.manifest.name)
            log(f"{app.manifest.name}: {redact(str(exc))}")
    if failed:
        # Their sign-in stays (still removed) so the next try can find their accounts again.
        raise DepartureError(f"{', '.join(failed)} couldn't delete their data yet. Nothing else waits; try again.")
    if later:
        waiting = records.get(SCOPE, DELETING)
        waiting[who["uid"]] = {"person": who, "apps": sorted(app.id for app in later), "since": _now()}
        records.put(SCOPE, DELETING, waiting)
    _delete_own(who["uid"])
    try:
        people.delete_person(username)
    except people.PeopleError as exc:
        raise DepartureError(str(exc)) from exc
    manifest["deleted_at"] = _now()
    _write(folder, manifest)
    if later:
        names = ", ".join(app.manifest.name for app in later)
        return f"{who['name']} is deleted; what they kept in {names} goes once that machine is back on."
    return f"{who['name']} and everything they kept are deleted. Their export can bring them back."


def _away(app: App, paths: RuntimePaths) -> bool:
    """Whether the app runs on another machine that isn't on right now."""
    try:
        machine = machine_registry.machine_of(app.id, paths)
    except LookupError:
        return False
    return not machine.is_home and machine.state != "on"


def finish_deleting(log, paths: RuntimePaths | None = None) -> None:
    """Delete what someone kept in apps whose machine was off when they were deleted, once it is on."""
    paths = paths or RuntimePaths()
    waiting = records.get(SCOPE, DELETING)
    if not waiting:
        return
    apps = {app.id: (app, hooks) for app, hooks in _apps(paths)}
    for uid, entry in list(waiting.items()):
        left = []
        for app_id in entry.get("apps") or []:
            found = apps.get(app_id)
            if found is None:
                continue  # uninstalled meanwhile: nothing of theirs is left there
            app, hooks = found
            if _away(app, paths):
                left.append(app_id)
                continue
            try:
                log(f"{app.manifest.name}: {hooks.delete_person(_context(app, log, paths), entry['person'])}")
            except (RuntimeError, OSError) as exc:
                left.append(app_id)
                log(f"{app.manifest.name}: {redact(str(exc))}")
        if left:
            entry["apps"] = left
        else:
            waiting.pop(uid)
    records.put(SCOPE, DELETING, waiting)


def bring_back(export_id: str, authentik_origin: str, paths: RuntimePaths | None = None) -> dict[str, Any]:
    """Re-add the person in ``export_id`` (same name, email and role) and wait for their apps.

    Returns ``people.add_person``'s answer (the person and their invitation)."""
    paths = paths or RuntimePaths()
    folder = _folder(export_id, paths)
    manifest = _read(folder)
    if _state(manifest) == "running":
        raise DepartureError("That export is still being made.")
    saved = manifest.get("person") or {}
    try:
        added = people.add_person(
            str(saved.get("name") or ""),
            str(saved.get("email") or ""),
            str(saved.get("role") or "member"),
            authentik_origin,
        )
    except people.PeopleError as exc:
        raise DepartureError(str(exc)) from exc
    person = added["person"]
    # A delete still waiting for another machine would now remove their new account there; what is
    # left there is theirs anyway, so it stays.
    deleting = records.get(SCOPE, DELETING)
    for key, entry in list(deleting.items()):
        if str((entry.get("person") or {}).get("email") or "").lower() == str(person.get("email") or "").lower():
            deleting.pop(key)
    records.put(SCOPE, DELETING, deleting)
    _restore_own(str(person["uid"]), folder / OWN)
    waiting = records.get(SCOPE, PENDING)
    waiting[export_id] = {"uid": person["uid"], "username": person["username"], "done": [OWN], "since": _now()}
    records.put(SCOPE, PENDING, waiting)
    manifest["restored_at"] = _now()
    manifest["restored_as"] = person["uid"]
    _write(folder, manifest)
    return added


def upkeep(log, paths: RuntimePaths | None = None) -> None:
    """Put each brought-back person's apps back as their accounts appear; tell an app's failure once."""
    paths = paths or RuntimePaths()
    finish_deleting(log, paths)
    waiting = records.get(SCOPE, PENDING)
    if not waiting:
        return
    for export_id, entry in list(waiting.items()):
        try:
            folder = _folder(export_id, paths)
            manifest = _read(folder)
            current = _person(str(entry.get("username") or ""))
        except DepartureError:
            waiting.pop(export_id, None)  # the export or the person is gone: nothing left to put back
            continue
        who = _hook_person(current)
        done = set(entry.get("done") or [])
        for app, hooks in _apps(paths):
            part = (manifest.get("apps") or {}).get(app.id) or {}
            if app.id in done or part.get("state") != "done" or not (folder / app.id).exists():
                continue
            try:
                said = hooks.restore_person(_context(app, log, paths), who, folder / app.id)
            except NotYet:
                continue
            except (RuntimeError, OSError) as exc:
                said = ""
                if app.id not in (entry.get("told") or []):
                    entry.setdefault("told", []).append(app.id)
                    alerts.tell(
                        str(current["uid"]),
                        f"restore-{export_id}-{app.id}",
                        f"{app.manifest.name} wasn't put back",
                        redact(str(exc)),
                        "/people",
                    )
                continue
            done.add(app.id)
            log(f"{app.manifest.name}: {said}")
        entry["done"] = sorted(done)
        wanted = {key for key, part in (manifest.get("apps") or {}).items() if part.get("state") == "done"}
        if wanted <= done:
            waiting.pop(export_id, None)
            alerts.tell(
                str(current["uid"]),
                f"restore-{export_id}",
                "Your things are back",
                "Everything from your export is back in your apps.",
                "/",
            )
    records.put(SCOPE, PENDING, waiting)


class _Pipe:
    """Where the zip is written: collects what zipfile writes, handed out as it comes (never seeked)."""

    def __init__(self) -> None:
        self.parts: list[bytes] = []
        self.written = 0

    def write(self, data: bytes) -> int:
        self.parts.append(bytes(data))
        self.written += len(data)
        return len(data)

    def tell(self) -> int:
        return self.written

    def flush(self) -> None:
        return None

    def take(self) -> bytes:
        data, self.parts = b"".join(self.parts), []
        return data


CHUNK = 1024 * 1024
# Photos and videos are compressed already; zipping them again only costs time.
STORED = frozenset({".jpg", ".jpeg", ".heic", ".png", ".gif", ".webp", ".mp4", ".mov", ".m4v", ".zip", ".gz"})


def zipped(export_id: str, paths: RuntimePaths | None = None) -> tuple[str, Iterator[bytes]]:
    """An export as one zip, made while it is downloaded: (its file name, its bytes in pieces)."""
    paths = paths or RuntimePaths()
    folder = _folder(export_id, paths)

    def pieces() -> Iterator[bytes]:
        pipe = _Pipe()
        with zipfile.ZipFile(pipe, "w", allowZip64=True) as archive:  # type: ignore[call-overload]  # a write-only stream
            for path in sorted(folder.rglob("*")):
                if not path.is_file() or path.is_symlink() or path.name.startswith("."):
                    continue
                kind = zipfile.ZIP_STORED if path.suffix.lower() in STORED else zipfile.ZIP_DEFLATED
                info = zipfile.ZipInfo.from_file(path, f"{export_id}/{path.relative_to(folder)}")
                info.compress_type = kind
                with path.open("rb") as source, archive.open(info, "w", force_zip64=True) as target:
                    while chunk := source.read(CHUNK):
                        target.write(chunk)
                        yield pipe.take()
                yield pipe.take()
        yield pipe.take()

    return f"{export_id}.zip", pieces()


def remove_export(export_id: str, paths: RuntimePaths | None = None) -> None:
    """Delete an export for good (an administrator's choice; it cannot be undone)."""
    paths = paths or RuntimePaths()
    folder = _folder(export_id, paths)
    waiting = records.get(SCOPE, PENDING)
    if export_id in waiting:
        raise DepartureError("Someone is still being brought back from it.")
    shutil.rmtree(folder)


def execute_claimed(store: JobStore, job: dict[str, Any], worker_id: str, root: Path) -> None:
    job_id = str(job["id"])
    actor = str(job.get("actor") or worker_id)
    params = job_params(job)
    action = params.get("action", "")
    teller = str(job.get("actor_subject") or "")
    store.transition(job_id, "running", actor=actor, detail="Working.", step_id=action)

    def log(line: str) -> None:
        store.append_event(job_id, "log", redact(line))

    started = time.monotonic()
    try:
        if action == "export":
            _export_id, done = export(params.get("username", ""), log)
        elif action == "delete":
            done = delete(params.get("username", ""), params.get("export", ""), log)
        else:
            raise DepartureError("Unsupported change.")
    except (DepartureError, OSError, KeyError, ValueError) as exc:
        detail = redact(str(exc))
        store.transition(job_id, "failed", actor=actor, detail=detail, error_code=f"{action}_failed")
        if teller:
            alerts.tell(teller, f"departure-{job_id}", "That didn't finish", detail, "/people")
        return
    store.transition(job_id, "succeeded", actor=actor, detail=done, step_id="complete")
    if teller and time.monotonic() - started > 30:
        alerts.tell(teller, f"departure-{job_id}", "Done", done, "/people")
