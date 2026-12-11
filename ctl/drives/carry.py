"""Carry one app's files to and from Mu3Lab's own folders, wherever the app runs.

Exports (ctl/household/departures.py) are kept on the home machine, but an app may run on another
machine and its files belong to the app's own user. ``carry_out`` brings a file or a folder of the
app's to the home machine, owned by the desktop login; ``carry_in`` takes one there, owned the way
the app needs. On the home machine each is one step of the file mover; for an app elsewhere the
files go through a staging folder with the same copy that moves apps between machines.
"""

from __future__ import annotations

import os
import secrets
import shlex
import shutil
from collections.abc import Callable
from pathlib import Path

from ctl.drives import libraries, transfer
from ctl.host.runtime import RuntimePaths
from ctl.machines import registry

Log = Callable[[str], None]


def machine(app_id: str, paths: RuntimePaths | None = None) -> registry.Machine | None:
    """The other machine an app runs on; None when it runs on the home machine."""
    try:
        found = registry.machine_of(app_id, paths or RuntimePaths())
    except LookupError:  # no machines recorded yet: everything runs here
        return None
    return None if found.is_home else found


def place(app_id: str, path: Path, paths: RuntimePaths | None = None) -> Path:
    """Where a path under Mu3Lab's data folder is on the app's own machine. Home may have moved a
    library to another drive (``libraries.real``); another machine keeps the usual place."""
    return path if machine(app_id, paths) else libraries.real(path, paths or RuntimePaths())


def _staging(folder: Path) -> Path:
    return folder / f".mu3lab-carry-{secrets.token_hex(6)}"


def carry_out(app_id: str, source: Path, name: str, target: Path, log: Log, *, timeout: int) -> None:
    """Copy ``source/name`` (``name`` empty: everything in ``source``) on the app's machine to
    ``target`` on the home machine (a file, or a folder when ``name`` is empty), owned by the desktop login."""
    owner = f"{os.getuid()}:{os.getgid()}"
    what = f"/from/{shlex.quote(name)}" if name else "/from/."
    into = f"/to/{shlex.quote(target.name)}"
    target.parent.mkdir(parents=True, exist_ok=True)
    elsewhere = machine(app_id)
    if elsewhere is None:
        transfer.mover(
            [f"mkdir -p {into if not name else '/to'} && cp -a {what} {into} && chown -R {owner} {into}"],
            [(source, "/from", True), (target.parent, "/to", False)],
            log,
            shell=True,
            timeout=timeout,
        )
        return
    staging = _staging(target.parent)
    log(f"Copying from {elsewhere.name}.")
    try:
        transfer.copy(transfer.Endpoint(elsewhere, source), transfer.Endpoint(None, staging), log, final=True)
        transfer.mover(
            [f"mkdir -p {into if not name else '/to'} && cp -a {what} {into} && chown -R {owner} {into}"],
            [(staging, "/from", True), (target.parent, "/to", False)],
            log,
            shell=True,
            timeout=timeout,
        )
    finally:
        transfer.delete(transfer.Endpoint(None, staging), log)


def carry_in(
    app_id: str,
    source: Path,
    target: Path,
    log: Log,
    *,
    timeout: int,
    owner: str = "",
    owner_of: Path | None = None,
) -> None:
    """Copy ``source`` (a file or a folder) on the home machine to ``target`` on the app's machine,
    owned by ``owner`` ("33:33"), or by whoever owns ``owner_of`` there, or left to root."""
    if owner:
        chown = f" && chown -R {shlex.quote(owner)} /to"
    elif owner_of is not None:
        chown = ' && chown -R "$(stat -c %u:%g /owner)" /to'
    else:
        chown = ""
    mounts_owner = [(owner_of, "/owner", True)] if owner_of is not None else []
    elsewhere = machine(app_id)
    if elsewhere is None:
        what = "/from/." if source.is_dir() else f"/from/{shlex.quote(source.name)}"
        into = "/to/" if source.is_dir() else f"/to/{shlex.quote(target.name)}"
        transfer.mover(
            [f"mkdir -p /to && cp -a {what} {into}{chown}"],
            [
                (source if source.is_dir() else source.parent, "/from", True),
                (target if source.is_dir() else target.parent, "/to", False),
                *mounts_owner,
            ],
            log,
            shell=True,
            timeout=timeout,
        )
        return
    # The copy between machines takes whole folders: a file travels in a folder of its own.
    outgoing = source if source.is_dir() else _staging(source.parent)
    try:
        if not source.is_dir():
            outgoing.mkdir()
            shutil.copyfile(source, outgoing / target.name)
        arriving = _staging((target if source.is_dir() else target.parent).parent)
        log(f"Copying to {elsewhere.name}.")
        try:
            transfer.copy(transfer.Endpoint(None, outgoing), transfer.Endpoint(elsewhere, arriving), log, final=True)
            landing = target if source.is_dir() else target.parent
            transfer.mover(
                [f"mkdir -p /to && cp -a /from/. /to/{chown}"],
                [(arriving, "/from", True), (landing, "/to", False), *mounts_owner],
                log,
                shell=True,
                timeout=timeout,
                context=transfer.context_of(elsewhere),
            )
        finally:
            transfer.delete(transfer.Endpoint(elsewhere, arriving), log)
    finally:
        if outgoing is not source:
            shutil.rmtree(outgoing, ignore_errors=True)
