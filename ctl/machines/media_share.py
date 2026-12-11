"""Media libraries kept on another machine, shown in Nextcloud on the home machine (owner, 2026-12-08).

Nextcloud reaches its own libraries as folders mounted into it; one on another machine isn't on this
disk. Each machine that holds libraries runs a small SFTP server (``platform/media-share``) on its
tailnet address, with the libraries mounted and one user whose password home keeps; Nextcloud shows
each library through its External storage's SFTP backend (``ctl.drives.storage.nextcloud_spec``). A
machine that is asleep or off leaves those folders unavailable in Nextcloud, nothing else.

Home only. Shortcut: Nextcloud on another machine still sees only that machine's libraries (no share
server on home); build one there when someone moves Nextcloud off home and wants home's libraries.
"""

from __future__ import annotations

import secrets
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.machines import agent_client, registry
from ctl.store.secret_file import write_atomic
from ctl.store.secrets import SecretStore

Log = Callable[[str], None]
SOURCE = Path(__file__).resolve().parents[2] / "platform" / "media-share"
PREFIX = "media-share-"
OVERRIDE = "docker-compose.share.yml"
PORT = 7736
USER = "mu3lab"
WWW_DATA = 33  # the owner Nextcloud gives the media libraries
UNAVAILABLE = frozenset({"asleep", "going_to_sleep", "offline", "leaving", "joining"})


class ShareError(RuntimeError):
    """Why a machine's media share couldn't be set up, as a sentence."""


def folder_name(machine: registry.Machine) -> str:
    return f"{PREFIX}{machine.id}"


def held(machine: registry.Machine, paths: RuntimePaths) -> list[tuple[str, Path]]:
    """The media libraries recorded on this machine: (folder name, folder there)."""
    from ctl.drives import libraries

    places = libraries.locations(paths)
    return sorted(
        (path.name, path)
        for library in libraries.catalog(paths)
        if library.id.startswith("media-")
        and library.id in places
        and libraries.record_machine(places[library.id], paths) == machine.id
        and (path := libraries.current(library, paths)).name
    )


def password(machine_id: str, paths: RuntimePaths) -> str:
    """The share's password for this machine, made once."""
    store = SecretStore(paths)
    scope = f"machine:{machine_id}"
    found = store.get(scope, "media_share_password")
    if not found:
        found = secrets.token_urlsafe(32)
        store.put(scope, "media_share_password", found)
        store.put(scope, "media_share_hash", _hash(found))
    return found


def _hash(secret: str) -> str:
    """A SHA-512 crypt hash, the form the server takes (``:e``), so its log never shows the password."""
    done = subprocess.run(
        ["openssl", "passwd", "-6", "-stdin"], input=secret, capture_output=True, text=True, timeout=30
    )
    if done.returncode or not done.stdout.startswith("$6$"):
        raise ShareError("The media share's password couldn't be prepared (openssl).")
    return done.stdout.strip()


def connection(machine: registry.Machine, paths: RuntimePaths) -> dict[str, str]:
    """How Nextcloud signs in to the machine's share (its SFTP storage settings)."""
    return {"host": f"{machine.tailnet_ip}:{PORT}", "user": USER, "password": password(machine.id, paths)}


def render(folders: list[tuple[str, Path]]) -> str:
    """The override mounting each library into the user's folder (the server keeps the user inside it)."""
    volumes = [f"{path}:/home/{USER}/{name}" for name, path in folders]
    return "# Written by Mu3Lab (ctl/machines/media_share.py); changes are replaced.\n" + yaml.safe_dump(
        {"services": {"sftp": {"volumes": volumes}}}, sort_keys=True
    )


def deploy(machine: registry.Machine, log: Log, paths: RuntimePaths | None = None) -> str:
    """Run (or take down) the machine's share for the libraries it holds; "up", "down" or "unchanged"."""
    paths = paths or RuntimePaths()
    folder = paths.projects / folder_name(machine)
    folders = held(machine, paths)
    if not folders:
        if not folder.is_dir():
            return "unchanged"
        actions.compose_down(folder, log, env={"MU3LAB_TAILNET_IP": "-", "MU3LAB_SHARE_USER": "-"})
        try:
            agent_client.AgentClient(machine, paths).delete_project(folder.name)
        except (agent_client.MachineUnreachable, agent_client.MachineAsleep) as exc:
            raise ShareError(str(exc)) from exc
        shutil.rmtree(folder, ignore_errors=True)
        return "down"
    password(machine.id, paths)
    files = {
        "docker-compose.yml": (SOURCE / "docker-compose.yml").read_text(encoding="utf-8"),
        OVERRIDE: render(folders),
    }
    folder.mkdir(mode=0o755, parents=True, exist_ok=True)
    changed = False
    for name, text in files.items():
        target = folder / name
        if not target.is_file() or target.read_text(encoding="utf-8") != text:
            write_atomic(target, text.encode())
            target.chmod(0o644)  # no secrets in these files
            changed = True
    running = _running(machine, log)
    if not changed and running:
        return "unchanged"
    try:
        agent_client.sync_folder(machine, folder.name, paths)
    except (agent_client.MachineUnreachable, agent_client.MachineAsleep) as exc:
        raise ShareError(str(exc)) from exc
    hashed = SecretStore(paths).get(f"machine:{machine.id}", "media_share_hash") or ""
    code, output = actions.compose_up(
        folder,
        log,
        timeout=600,
        env={
            "MU3LAB_TAILNET_IP": machine.tailnet_ip,
            "MU3LAB_SHARE_USER": f"{USER}:{hashed}:e:{WWW_DATA}:{WWW_DATA}",
        },
        extra_files=[folder / OVERRIDE],
        recreate=changed,
    )
    if code:
        raise ShareError(f"The media share on {machine.name} couldn't start: {output.strip()[-200:]}")
    return "up"


def _running(machine: registry.Machine, log: Log) -> bool:
    rc, output = actions.docker_cmd(
        ["docker", "ps", "--quiet", "--filter", "label=com.docker.compose.project=mu3lab-media-share"],
        log,
        timeout=60,
        context=machine.context,
    )
    return rc == 0 and bool(output.strip())


def reconcile(log: Log, paths: RuntimePaths | None = None) -> dict[str, Any]:
    """Every other machine's share as its libraries need; a machine that isn't available is left for later."""
    paths = paths or RuntimePaths()
    results: dict[str, Any] = {}
    for machine in registry.all_machines(paths):
        if machine.is_home or machine.state in UNAVAILABLE:
            continue
        try:
            results[machine.id] = deploy(machine, log, paths)
        except (ShareError, OSError) as exc:
            log(f"The media share on {machine.name} wasn't updated: {exc}")
            results[machine.id] = "failed"
    return results
