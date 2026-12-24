"""A second copy of the backups, kept on another machine (Settings > Backups).

WHAT: After backups run, Kopia copies its whole repository from home's backup folder to a
      folder on another machine (``<drive>/mu3lab-backups-copy/kopia``; on that machine's main drive
      ``/srv/mu3lab/backups-copy/kopia``), and Mu3Lab opens the copy there read-only to prove it holds the
      backups. The copying is Kopia's own (``kopia repository sync-to``); Mu3Lab decides when, and opens a
      receiver there for as long as it takes: rclone, from Kopia's own image, on the machine's tailnet
      address with a password for that one copy. Home's key there can only control Docker, so Kopia's
      SFTP can't be used without loosening it.
WHY:  The backups sit beside the data they protect: a home machine that dies, burns or is stolen takes
      them with it. With the copy, either computer can be lost and a full set of backups remains, and
      ``./install.sh --restore`` rebuilds from the copy's folder as it is.

Kopia's repository only ever adds files until its maintenance removes unused ones, so a copy made
while no backup runs is a complete repository. A copy is made at most once per finished backup run
(``due``), only while no backup uploads and the other machine is on; a machine that sleeps is woken
for its own backups already, and the copy follows when it is next on. Home only.
"""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ctl.backup import backup_location, backup_service, backups, remote
from ctl.drives import transfer
from ctl.host import actions, job_guard
from ctl.host.runtime import RuntimePaths
from ctl.machines import drive_list, placement, registry
from ctl.store import records

Log = Callable[[str], None]
SERVICE_ID = "system:backup-copy"
ACTION = "copy"
RECORD = ("backup", "second-copy")
FOLDER = "mu3lab-backups-copy"
USER = "mu3lab"
ATTEMPTS = 5  # each goes on where the last one stopped
# An alert says the copy is behind once it is this much older than the newest backup.
BEHIND = timedelta(days=8)


class CopyError(RuntimeError):
    """Why the second copy couldn't be chosen or made, as a sentence."""


def settings(paths: RuntimePaths | None = None) -> dict[str, Any]:
    """The choice and the last copy: machine, drive, path, copied_at, newest (backup copied), ok, detail."""
    return records.get(*RECORD, paths or RuntimePaths())


def place(drive: placement.Drive, paths: RuntimePaths) -> Path:
    """The copy's folder on that drive: beside Mu3Lab's own folders on the main drive, else at the drive's top."""
    if drive.id == placement.MAIN:
        return paths.root / "backups-copy"  # never in state/, which is replaced when a machine becomes home
    return Path(drive.path) / FOLDER


def choose(machine_id: str, drive_id: str, paths: RuntimePaths | None = None) -> dict[str, Any]:
    """Keep the copy on this machine's drive (``machine_id`` empty: no copy). Raises CopyError."""
    paths = paths or RuntimePaths()
    if not machine_id:
        records.put(*RECORD, {}, paths)
        return {}
    try:
        machine = registry.get(machine_id, paths)
    except LookupError as exc:
        raise CopyError("There is no such machine.") from exc
    if machine.is_home:
        raise CopyError("The copy goes on another machine than the backups themselves.")
    drives = {drive.id: drive for drive in drive_list.of_machine(machine, paths, live=False)}
    drive = drives.get(drive_id or placement.MAIN)
    if drive is None:
        raise CopyError(f"{machine.name} has no such drive.")
    if drive.problem:
        raise CopyError(drive.problem)
    chosen = {
        "machine": machine.id,
        "drive": drive.id,
        "path": str(place(drive, paths)),
        "chosen_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    old = settings(paths)
    records.put(*RECORD, chosen if old.get("path") != chosen["path"] else {**old, **chosen}, paths)
    return chosen


def newest_backup(paths: RuntimePaths) -> str:
    """When the newest backup of anything finished, as Kopia said (``backups.record_backup``)."""
    return max(
        (
            str(records.get("backup-apps", key, paths).get("completed_at") or "")
            for key in records.names("backup-apps", paths)
        ),
        default="",
    )


def _uploading(paths: RuntimePaths) -> bool:
    """Whether any backup is being made now, here or on another machine."""
    if records.names(backup_service.HOLDS, paths):
        return True
    try:
        if any(item.get("status") == "UPLOADING" for item in backup_service.source_status(paths).values()):
            return True
    except OSError:
        return True  # unsure: wait for the next pass
    return any(remote.client_state(machine.id, paths)[1] for machine in remote.others(paths))


def _damaged(paths: RuntimePaths) -> bool:
    """Whether the last check of the backups failed: copying them now would replace a good copy with a bad one."""
    return records.get("backup", "repository", paths).get("ok") is False


def due(paths: RuntimePaths | None = None) -> bool:
    """Whether to copy now: chosen, a backup finished since the last copy, nothing uploads, the machine is on."""
    paths = paths or RuntimePaths()
    chosen = settings(paths)
    if not chosen.get("machine"):
        return False
    newest = newest_backup(paths)
    if not newest or (chosen.get("newest") and _when(newest) <= _when(str(chosen["newest"]))):
        return False
    try:
        machine = registry.get(str(chosen["machine"]), paths)
    except LookupError:
        return False
    return machine.state == "on" and not machine.is_home and not _damaged(paths) and not _uploading(paths)


def behind(paths: RuntimePaths | None = None) -> str:
    """The machine's name when its copy is more than ``BEHIND`` older than the newest backup, else ""."""
    paths = paths or RuntimePaths()
    chosen = settings(paths)
    newest = newest_backup(paths)
    if not chosen.get("machine") or not newest:
        return ""
    # Until the first copy is made, it is counted from when the machine was chosen.
    reference = str(chosen.get("newest") or chosen.get("chosen_at") or "")
    try:
        late = _when(newest) - _when(reference)
    except ValueError:
        return ""
    if late <= BEHIND:
        return ""
    try:
        return registry.get(str(chosen["machine"]), paths).name
    except LookupError:
        return ""


def _when(stamp: str) -> datetime:
    """Kopia's and Mu3Lab's times (``...Z`` or ``+00:00``), comparable."""
    when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _verify(machine: registry.Machine, folder: Path, log: Log, paths: RuntimePaths) -> int:
    """Open the copy on its machine read-only, with the repository's password; how many backups it holds."""
    script = (
        "kopia repository connect filesystem --path=/repo --readonly >/dev/null && kopia snapshot list --all --json"
    )
    rc, output = actions.docker_cmd(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "-e",
            "KOPIA_PASSWORD",
            "-e",
            "KOPIA_CHECK_FOR_UPDATES=false",
            "-v",
            f"{folder}:/repo:ro",
            "--entrypoint",
            "sh",
            backups.KOPIA_IMAGE,
            "-c",
            script,
        ],
        log,
        timeout=1800,
        env={"KOPIA_PASSWORD": backups.repository_password(paths)},
        context=machine.context,
    )
    start = output.find("[")
    try:
        listed = json.loads(output[start:]) if rc == 0 and start >= 0 else None
    except ValueError:
        listed = None
    if not isinstance(listed, list):
        raise CopyError(f"The copy on {machine.name} didn't open as a backup repository: {output.strip()[-300:]}")
    return len(listed)


def _send(machine: registry.Machine, target: Path, log: Log, paths: RuntimePaths) -> None:
    """Have Kopia bring the copy up to date, through a receiver on the machine that lives only as long as this."""
    address = f"{transfer.address(machine)}:{transfer.RSYNC_PORT}"
    name, secret = f"mu3lab-backup-copy-{secrets.token_hex(4)}", secrets.token_urlsafe(32)
    receiver = ["docker", "run", "-d", "--rm", "--name", name, "--network", "host", "-e", "RCLONE_USER"]
    receiver += ["-e", "RCLONE_PASS", "-v", f"{target}:/repo", "--entrypoint", "rclone", backups.KOPIA_IMAGE]
    receiver += ["serve", "webdav", "/repo", "--addr", address]
    try:
        rc, output = actions.docker_cmd(
            receiver, log, timeout=1800, env={"RCLONE_USER": USER, "RCLONE_PASS": secret}, context=machine.context
        )
        if rc:
            raise CopyError(f"{machine.name} couldn't take the copy: {output.strip()[-300:]}")
        # Everything new is there before anything old goes, so a copy that is cut off still opens.
        for delete in (False, True):
            for attempt in range(1, ATTEMPTS + 1):
                time.sleep(attempt)  # the receiver takes a moment to start, and a lost connection to come back
                rc, output = backups.sync_to(f"http://{address}", USER, secret, log, delete=delete, paths=paths)
                if rc == 0:
                    break
            else:
                raise CopyError(f"The copy to {machine.name} stopped: {output.strip()[-300:]}")
    finally:
        # Even a cancelled job must close the door it opened; Kopia's sending ends with it.
        with job_guard.uncancellable():
            actions.docker_cmd(["docker", "stop", "--time", "3", name], log, timeout=60, context=machine.context)


def run(log: Log, paths: RuntimePaths | None = None) -> str:
    """Make the copy now and check it; returns a sentence. Raises CopyError (the last copy stays as it was)."""
    paths = paths or RuntimePaths()
    chosen = settings(paths)
    if not chosen.get("machine"):
        raise CopyError("No machine is chosen for the copy.")
    machine = registry.get(str(chosen["machine"]), paths)
    if machine.is_home:
        raise CopyError(f"{machine.name} is the home machine now, so the copy waits until another one is.")
    if machine.state != "on":
        raise CopyError(f"{machine.name} isn't on, so the copy waits for it.")
    if _damaged(paths):
        raise CopyError(f"The last check of your backups failed, so the copy on {machine.name} is left as it is.")
    source = backup_location.folder(paths) / "kopia"
    if not (source / backups.REPOSITORY_MARKER).is_file():
        raise CopyError("There are no backups to copy yet.")
    newest = newest_backup(paths)
    target = Path(str(chosen["path"])) / "kopia"
    log(f"Copying the backups to {machine.name} ({target}).")
    try:
        _send(machine, target, log, paths)
    except transfer.TransferError as exc:
        raise CopyError(f"The copy to {machine.name} stopped: {exc}") from exc
    count = _verify(machine, target, log, paths)
    size = transfer.size(target, log, context=machine.context) or 0
    now = datetime.now(UTC).isoformat(timespec="seconds")
    records.put(
        *RECORD,
        {
            **settings(paths),
            "copied_at": now,
            "newest": newest,
            "ok": True,
            "detail": "",
            "bytes": size,
            "backups": count,
        },
        paths,
    )
    return f"The backups were copied to {machine.name} and checked there: {count} backups, {size / 1e9:.1f} GB."


def failed(detail: str, paths: RuntimePaths | None = None) -> None:
    """Note the last attempt failed (shown in Settings); the copy made before stays."""
    paths = paths or RuntimePaths()
    records.put(*RECORD, {**settings(paths), "ok": False, "detail": detail}, paths)


def status(paths: RuntimePaths | None = None) -> dict[str, Any]:
    """What Settings > Backups shows about the copy."""
    paths = paths or RuntimePaths()
    chosen = settings(paths)
    if not chosen.get("machine"):
        return {"machine_id": ""}
    try:
        name = registry.get(str(chosen["machine"]), paths).name
    except LookupError:
        name = ""
    return {
        "machine_id": str(chosen["machine"]),
        "machine": name,
        "drive": str(chosen.get("drive") or ""),
        "path": str(chosen.get("path") or ""),
        "copied_at": str(chosen.get("copied_at") or ""),
        "bytes": int(chosen.get("bytes") or 0),
        "backups": int(chosen.get("backups") or 0),
        "last_ok": bool(chosen.get("ok", True)),
        "detail": str(chosen.get("detail") or ""),
        "behind": bool(behind(paths)),
    }


def off_device(paths: RuntimePaths | None = None) -> bool:
    """Whether a checked copy of the newest backups exists on another machine."""
    chosen = settings(paths or RuntimePaths())
    return bool(chosen.get("machine") and chosen.get("copied_at") and chosen.get("ok", True)) and not behind(paths)


def execute_claimed(store, job: dict, worker_id: str, root: Path) -> None:
    """The "Copy the backups" job."""
    from ctl.tasks.jobs import redact

    job_id = str(job["id"])
    actor = str(job.get("actor") or worker_id)
    store.transition(job_id, "running", actor=actor, detail="Copying the backups.", step_id="copy")
    try:
        done = run(lambda line: store.append_event(job_id, "log", line))
    except (CopyError, OSError, LookupError) as exc:
        failed(redact(str(exc)))
        store.transition(job_id, "failed", actor=actor, detail=redact(str(exc)), error_code="backup_copy_failed")
        return
    store.transition(job_id, "succeeded", actor=actor, detail=done, step_id="complete")
