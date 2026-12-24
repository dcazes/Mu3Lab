"""Copy files between folders and named volumes, on one machine or from one machine to another.

Moving a library to another drive and moving an app to another machine both copy a lot of data
while the apps keep working, check that copy byte for byte (``check``), copy what changed meanwhile
once they are stopped, and compare again before anything is switched, reading only the files changed
since the check. This is that one piece of code.

All file work runs as root in a throwaway container (``platform/file-mover``) that sees only the
places involved. On one machine the copy is a local rsync in one container with no network. Between
two machines the target runs a short-lived rsync server (the receiver) in its own container on the
host network, listening on its tailnet address only, and the source's container (the sender) pushes
to it:

- the receiver lets in only the source's tailnet address, and only with this move's secret;
- the secret is made fresh for each copy and reaches each container through its environment into a
  file inside it, so it is never on a command line (``docker`` is given the variable's name only);
- the receiver is always stopped when the copy ends, whether it worked or not.

Starting and stopping one takes seconds each time: ``receiving`` keeps one open for several copies.
"""

from __future__ import annotations

import ipaddress
import re
import secrets
import shlex
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import NamedTuple

import yaml

from ctl.host import actions, job_guard
from ctl.machines import RSYNC_PORT, registry
from ctl.machines.registry import Machine

Log = Callable[[str], None]
MOVER = Path(__file__).resolve().parents[2] / "platform" / "file-mover" / "docker-compose.yml"
COPY_TIMEOUT = 24 * 3600
SECRET_ENV = "MU3LAB_MOVE_SECRET"
MODULE, USER = "move", "mu3lab"
# rsync's itemized lines (">fc......... name", "*deleting name"): any at all is a difference.
_DIFFERENCE = re.compile(r"^[<>ch.*][fdLDS]")
# rsync's exit codes for a connection that isn't there: not listening yet (10), dropped (12), silent (30, 35).
_CONNECTION_LOST = (10, 12, 30, 35)
_RETRIES = 20  # each waits a second longer than the last: three and a half minutes in all
# Half-sent files wait in their own folder, never under the file's real name, and are carried on from there.
# The time limit is for a connection that went silent; reading one huge file in full is silent too, so it is long.
_RESUMABLE = ("--partial-dir=.rsync-partial", "--timeout=1800")
# rsync's exit code when a file was deleted while it copied, as apps that keep working do.
_VANISHED = 24
# How often a long copy reports how far it is, and notices a pause.
PROGRESS_SECONDS = 30
_DAY = 24 * 3600
_CHECK_MARGIN = 600  # a write can reach a file's change time some seconds late


class TransferError(RuntimeError):
    """A file step failed; the message is safe to show."""


class Endpoint(NamedTuple):
    """Where files are: a folder (a ``Path``) or a named volume (its name) on a machine.

    ``machine`` None is the home machine.
    """

    machine: Machine | None
    place: Path | str

    @property
    def context(self) -> str | None:
        return context_of(self.machine)


class _Door(NamedTuple):
    """A receiver that is open: where it listens, its secret, and the module of each place it takes."""

    address: str
    secret: str
    modules: dict[tuple[str | None, Path | str], str]


_open_door: ContextVar[_Door | None] = ContextVar("open_door", default=None)


def context_of(machine: Machine | None) -> str | None:
    """The Docker context of a machine; None for home, whose commands carry no context."""
    return None if machine is None or machine.is_home else machine.context


def _same_machine(source: Endpoint, target: Endpoint) -> bool:
    return source.context == target.context


def _image() -> str:
    document = yaml.safe_load(MOVER.read_text(encoding="utf-8"))
    return str(document["services"]["mover"]["image"])


# ---------------------------------------------------------------- one step as root


def mover(
    arguments: list[str],
    mounts: list[tuple[Path | str, str, bool]],
    log: Log,
    *,
    shell: bool = False,
    timeout: int = 600,
    context: str | None = None,
    network: bool = False,
    env: dict[str, str] | None = None,
    name: str = "",
    accept: int = 0,
) -> str:
    """One step as root in the file mover on the ``context`` machine, seeing only ``mounts``.

    A mount's source is a folder (``Path``) or a named volume (its name). The container has no
    network unless ``network`` asks for the host's (the copy between machines). ``env`` names
    variables the container gets from this process's environment; their values never appear in
    the command. ``name`` names the container, so a pause can stop it. ``accept`` is one more
    exit code that is no failure.
    """
    if not network and not env and all(isinstance(source, Path) for source, _target, _ro in mounts):
        command = ["docker", "compose", "-f", str(MOVER), "run", "--rm", "--no-deps"]
        if name:
            command.extend(["--name", name])
        if shell:
            command.extend(["--entrypoint", "sh"])
        for source, target, read_only in mounts:
            command.extend(["-v", f"{source}:{target}{':ro' if read_only else ''}"])
        command.extend(["mover", *(["-c", arguments[0]] if shell else arguments)])
        rc, output = actions.docker_cmd_stream(command, log, timeout=timeout, context=context)
    else:
        _have_image(context, log)
        command = _run(mounts, network=network, env=env, shell=shell, name=name)
        command.extend(["-c", arguments[0]] if shell else arguments)
        rc, output = actions.docker_cmd_stream(command, log, timeout=timeout, env=_values(env), context=context)
    if rc and rc != accept:
        raise TransferError(f"A file step failed (code {rc}): {output.strip()[-400:]}")
    return output


def _run(
    mounts: list[tuple[Path | str, str, bool]],
    *,
    network: bool,
    env: dict[str, str] | None,
    shell: bool,
    detach: str = "",
    name: str = "",
) -> list[str]:
    """``docker run`` for the file mover up to the image; the caller adds what it runs."""
    command = ["docker", "run", "--rm", *(["-d", "--name", detach] if detach else [])]
    if name:
        command.extend(["--name", name])
    command.extend(["--network", "host" if network else "none"])
    if shell:
        command.extend(["--entrypoint", "sh"])
    for name in env or {}:
        command.extend(["-e", name])  # the name only: docker takes the value from its own environment
    for source, target, read_only in mounts:
        command.extend(["-v", f"{source}:{target}{':ro' if read_only else ''}"])
    return [*command, _image()]


def _values(env: dict[str, str] | None) -> dict[str, str] | None:
    return dict(env) if env else None


def _have_image(context: str | None, log: Log) -> None:
    """Make sure the file mover's image is on the machine: Compose pulls or builds it the first time."""
    command = ["docker", "compose", "-f", str(MOVER), "run", "--rm", "--no-deps", "--entrypoint", "true", "mover"]
    rc, output = actions.docker_cmd_stream(command, log, timeout=1800, context=context)
    if rc:
        raise TransferError(f"The file mover could not be prepared: {output.strip()[-400:]}")


# ---------------------------------------------------------------- sizes and deleting


def size(place: Path | str, log: Log = lambda _line: None, *, context: str | None = None) -> int | None:
    """Bytes in a folder or named volume on the ``context`` machine, counted as root; None when it isn't there.

    A folder is looked at through its parent, so a missing one is not created by being mounted.
    """
    if isinstance(place, str):
        rc, _output = actions.docker_cmd(["docker", "volume", "inspect", place], log, timeout=60, context=context)
        if rc:
            return None
        output = mover(["du -sb /in | cut -f1"], [(place, "/in", True)], log, shell=True, context=context)
    else:
        script = f"[ -d /parent/{shlex.quote(place.name)} ] && du -sb /parent/{shlex.quote(place.name)} | cut -f1 || echo none"
        output = mover([script], [(place.parent, "/parent", True)], log, shell=True, context=context)
    lines = [line.strip() for line in output.strip().splitlines() if line.strip().isdigit() or line.strip() == "none"]
    return int(lines[-1]) if lines and lines[-1].isdigit() else None


def listing(folder: Path, depth: int, log: Log = lambda _line: None, *, context: str | None = None) -> list[str]:
    """The paths exactly ``depth`` levels under a folder on the ``context`` machine, relative to it, read as root.

    Empty when the folder isn't there; like ``size`` it is looked at through its parent, so it is not created.
    """
    name = shlex.quote(folder.name)
    script = (
        f"[ -d /parent/{name} ] && cd /parent/{name} && "
        f"find . -mindepth {depth} -maxdepth {depth} | sed 's|^\\./||'; true"
    )
    output = mover([script], [(folder.parent, "/parent", True)], log, shell=True, context=context)
    return [line for line in output.splitlines() if line.strip()]


def delete(endpoint: Endpoint, log: Log) -> None:
    """Delete a folder (its contents, then the folder) or a named volume. Nothing happens when it isn't there."""
    context = endpoint.context
    place = endpoint.place
    if isinstance(place, str):
        rc, output = actions.docker_cmd(["docker", "volume", "rm", place], log, timeout=300, context=context)
        if rc and "no such volume" not in output.lower():
            raise TransferError(f"A volume could not be deleted: {output.strip()[-400:]}")
        return
    if place.name in {"", ".", ".."}:
        # `/parent/` + "" or ".." is the parent itself or the folder above it: never what a caller means to delete.
        raise TransferError(f"Mu3Lab will not delete {place}: it is not a folder of its own.")
    name = shlex.quote(place.name)
    script = f"[ -d /parent/{name} ] && find /parent/{name} -mindepth 1 -delete && rmdir /parent/{name}; true"
    mover([script], [(place.parent, "/parent", False)], log, shell=True, timeout=COPY_TIMEOUT, context=context)


# ---------------------------------------------------------------- copying


def copy(source: Endpoint, target: Endpoint, log: Log, *, final: bool, exclude: tuple[str, ...] = ()) -> None:
    """Make ``target`` a copy of ``source``, deleting what the source no longer has.

    Called twice: first while the apps keep working (``final`` False), then once they are stopped
    (``final`` True) for what changed meanwhile. The two passes run the same rsync: the second one
    only has the changes left to send, and the wording of the log is the difference. ``exclude``
    names paths (rsync patterns, such as ``/marker``) that are never copied or deleted at the target.
    """
    door = _open_door.get()
    if door is None or (target.context, target.place) not in door.modules:  # an open receiver has the place already
        _prepare(target, log)
    log("Copying what changed meanwhile." if final else "Copying while the apps keep working. This can take a while.")
    # The last copy compares times to the nanosecond: rsync's whole seconds miss a change made right after a copy.
    flags = [*_flags(exclude), *(["--modify-window=-1"] if final else [])]
    _pausable(source, target, flags, log, progress=True)


def check(source: Endpoint, target: Endpoint, log: Log, *, exclude: tuple[str, ...] = ()) -> float | None:
    """Read both copies in full while the apps keep working, and send again what differs.

    Returns when it began, for ``compare`` to read only what changed since; None when a file of the
    copy was wrong though nothing about the original had changed, so ``compare`` reads everything.
    """
    log("Checking every file of the copy while the apps keep working. This reads both copies.")
    began = _clock()
    flags = [*_flags(exclude), "--checksum", "--itemize-changes", "--omit-dir-times"]
    lines = _pausable(source, target, flags, log).splitlines()
    # ">fc........": the contents differ, the size and time don't.
    wrong = any(re.match(r"^[<>]fc\.\.", line) for line in lines)
    if wrong or (lines and "earlier output lines omitted" in lines[0]):
        log("Some files of the copy were not right and were sent again, so every file is compared once more.")
        return None
    return began


def _clock() -> float:
    """Seconds that also pass while the computer sleeps, whatever is done to its clock."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def _pausable(
    source: Endpoint,
    target: Endpoint,
    flags: list[str],
    log: Log,
    *,
    progress: bool = False,
    read_only: bool = False,
    changed_days: int = 0,
) -> str:
    """``_rsync`` for hours of work: pausing the job stops it."""
    name = f"mu3lab-copy-{secrets.token_hex(4)}"
    with _watching(source, target, name, progress=progress):
        try:
            return _rsync(
                source,
                target,
                flags,
                log,
                timeout=COPY_TIMEOUT,
                read_only=read_only,
                name=name,
                changed_days=changed_days,
            )
        except TransferError:
            job_guard.checkpoint()  # a pause stopped it: the job ends cancelled, not failed
            raise


@contextmanager
def _watching(source: Endpoint, target: Endpoint, name: str, *, progress: bool) -> Iterator[None]:
    """While a job copies: stop the copy when it is paused, and with ``progress`` report how far it is.

    A cancel otherwise waits for the running command to end (``job_guard``), which for a big
    library is hours. What was copied stays; starting the move again sends only the rest.
    """
    execution = job_guard.current()
    if execution is None:
        yield
        return
    done = threading.Event()

    def stop_asked() -> bool:
        reason = execution.store.interruption(execution.job_id, execution.worker_id)
        return bool(reason) and not (reason == job_guard.CANCELLED and execution.shielded)

    def watch() -> None:
        total = (size(source.place, context=source.context) or 0) if progress else 0
        first: tuple[float, int] | None = None
        measure_at = 0.0
        while not done.wait(PROGRESS_SECONDS):
            if stop_asked():
                actions.docker_cmd(
                    ["docker", "stop", "--time", "3", name], lambda _line: None, timeout=60, context=source.context
                )
                return
            started = time.monotonic()
            if not total or started < measure_at:
                continue
            copied = size(target.place, context=target.context) or 0
            # Measuring reads the whole folder tree: at most a tenth of the time, so the drive stays free to copy.
            measure_at = time.monotonic() + 9 * (time.monotonic() - started)
            first = first or (time.monotonic(), copied)
            if not done.is_set():
                execution.store.append_event(execution.job_id, "progress", progress_text(copied, total, first))

    def guarded() -> None:
        try:
            watch()
        except Exception:  # a failed size check must not touch the copy itself
            pass

    thread = threading.Thread(target=guarded, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()


def progress_text(copied: int, total: int, first: tuple[float, int], now: float | None = None) -> str:
    """The line a copy reports, such as "Copied 31.2 of 68.0 GB (45%), about 25 min left."."""
    started, at_start = first
    elapsed = (time.monotonic() if now is None else now) - started
    rate = (copied - at_start) / elapsed if elapsed > 0 else 0
    left = f", about {max(1, round((total - copied) / rate / 60))} min left" if rate > 0 and copied < total else ""
    percent = min(100, copied * 100 // total)
    return f"Copied {copied / 1e9:.1f} of {total / 1e9:.1f} GB ({percent}%){left}."


def compare(
    source: Endpoint, target: Endpoint, log: Log, *, exclude: tuple[str, ...] = (), since: float | None = None
) -> list[str]:
    """Every difference between the two copies, file by file (an empty list: they match).

    Dry runs, which write nothing. ``since`` is what ``check`` returned: then every file's presence, size,
    time and owner is compared, and the contents of those that changed since. Without it both copies are
    read in full.
    """
    # A folder's own date is no difference: two copies into one folder (state and its databases) always change it.
    flags = [*_flags(exclude), "--dry-run", "--itemize-changes", "--omit-dir-times"]
    if since is None:
        log("Comparing every file of the copy with the original, byte for byte. This reads both copies.")
        output = _pausable(source, target, [*flags, "--checksum"], log, read_only=True)
    else:
        log("Comparing the copy with the original, byte for byte where files changed since the check.")
        output = _pausable(source, target, flags, log, read_only=True)
        # shortcut: whole days, all the file mover's find can tell, so files up to a day older are read again
        days = int((_clock() - since + _CHECK_MARGIN) // _DAY) + 1
        output += "\n" + _pausable(source, target, [*flags, "--checksum"], log, read_only=True, changed_days=days)
    return [line for line in output.splitlines() if _DIFFERENCE.match(line)]


def _flags(exclude: tuple[str, ...]) -> list[str]:
    return ["-aHAX", "--numeric-ids", "--delete", *(f"--exclude={pattern}" for pattern in exclude)]


def _prepare(target: Endpoint, log: Log) -> None:
    """Make the target place exist: its folder, or a volume of the same name."""
    context = target.context
    if isinstance(target.place, str):
        rc, output = actions.docker_cmd_stream(
            ["docker", "volume", "create", target.place], log, timeout=120, context=context
        )
        if rc:
            raise TransferError(f"A volume could not be made: {output.strip()[-400:]}")
        return
    parent, name = target.place.parent, shlex.quote(target.place.name)
    mover([f"mkdir -p /parent/{name}"], [(parent, "/parent", False)], log, shell=True, context=context)


def _rsync(
    source: Endpoint,
    target: Endpoint,
    flags: list[str],
    log: Log,
    *,
    timeout: int,
    read_only: bool = False,
    name: str = "",
    changed_days: int = 0,
) -> str:
    """Run one rsync from the source to the target, wherever they are; returns its output.

    ``changed_days`` looks only at the source's files that changed in that many days.
    """
    accept = 0 if read_only else _VANISHED  # a comparison never overlooks a file that went away
    listed = ""
    if changed_days:
        # By change time, which no program can set back. The list stays in the container: it can be any length.
        listed = f"cd /from && find . -type f -ctime -{changed_days} -print0 > /tmp/changed || exit 1; "
        flags = [*flags, "--from0", "--files-from=/tmp/changed"]
    if _same_machine(source, target):
        mounts = [(source.place, "/from", True), (target.place, "/to", read_only)]
        if listed:
            script = listed + shlex.join(["rsync", *flags, "/from/", "/to/"])
            return mover(
                [script], mounts, log, shell=True, timeout=timeout, context=source.context, name=name, accept=accept
            )
        return mover(
            [*flags, "/from/", "/to/"],
            mounts,
            log,
            timeout=timeout,
            context=source.context,
            name=name,
            accept=accept,
        )
    door = _open_door.get()
    if door and (module := door.modules.get((target.context, target.place))):
        return _send(source, flags, door, module, log, timeout=timeout, name=name, first=listed, accept=accept)
    # The receiver stays writable even for the comparison: rsync's server refuses any push into a
    # read-only module, a dry run included, and a dry run writes nothing.
    with _receiver(source.machine, [target], log) as door:
        return _send(source, flags, door, MODULE, log, timeout=timeout, name=name, first=listed, accept=accept)


@contextmanager
def receiving(source: Machine | None, targets: Iterable[Endpoint], log: Log) -> Iterator[None]:
    """One receiver for every copy and comparison from ``source`` to these places on one other machine, until it ends."""
    with _receiver(source, list(dict.fromkeys(targets)), log) as door:
        token = _open_door.set(door)
        try:
            yield
        finally:
            _open_door.reset(token)


def address(machine: Machine | None) -> str:
    """A machine's tailnet address, checked: it is written into a script that runs as root."""
    found = machine or registry.home()
    try:
        return str(ipaddress.ip_address(found.tailnet_ip))
    except ValueError as exc:
        raise TransferError(
            f"{found.name} has no private address yet, so files can't be copied to or from it."
        ) from exc


@contextmanager
def _receiver(source: Machine | None, targets: list[Endpoint], log: Log) -> Iterator[_Door]:
    """An rsync server on the targets' machine for this copy only, with a module for each place."""
    listen, allowed, secret = address(targets[0].machine), address(source), secrets.token_urlsafe(32)
    folders = {f"{MODULE}{number or ''}": f"/to{number or ''}" for number in range(len(targets))}
    name = f"mu3lab-move-{secrets.token_hex(4)}"
    # rsync's default chroot stays on: without it the server rewrites every symlink it receives.
    lines = [
        f"port = {RSYNC_PORT}",
        f"address = {listen}",
        "pid file = /tmp/rsyncd.pid",
    ]
    for module, folder in folders.items():
        lines += [
            f"[{module}]",
            f"path = {folder}",
            "read only = false",
            "uid = 0",
            "gid = 0",
            f"auth users = {USER}",
            "secrets file = /tmp/rsyncd.secrets",
            f"hosts allow = {allowed}",
            "hosts deny = *",
        ]
    script = (
        "umask 077; "
        f'printf "%s:%s\\n" {USER} "${SECRET_ENV}" > /tmp/rsyncd.secrets; '
        f"printf '%s\\n' {' '.join(shlex.quote(line) for line in lines)} > /tmp/rsyncd.conf; "
        "exec rsync --daemon --no-detach --config=/tmp/rsyncd.conf"
    )
    context = targets[0].context
    mounts = [(target.place, folder, False) for target, folder in zip(targets, folders.values(), strict=True)]
    try:
        _have_image(context, log)
        command = _run(mounts, network=True, env={SECRET_ENV: ""}, shell=True, detach=name)
        rc, output = actions.docker_cmd_stream(
            [*command, "-c", script], log, timeout=300, env={SECRET_ENV: secret}, context=context
        )
        if rc:
            raise TransferError(f"The copy could not start on the other machine: {output.strip()[-400:]}")
        places = [(target.context, target.place) for target in targets]
        yield _Door(listen, secret, dict(zip(places, folders, strict=True)))
    finally:
        # Even a cancelled job must close the door it opened.
        with job_guard.uncancellable():
            actions.docker_cmd(["docker", "stop", "--time", "3", name], log, timeout=60, context=context)


def _retrying(command: str) -> str:
    """Shell that runs an rsync again while its connection is what failed, and ends with its exit code."""
    lost = "|".join(map(str, _CONNECTION_LOST))
    return (
        f"n=0; while :; do {command}; rc=$?; "
        f'case "$rc" in {lost}) ;; *) exit "$rc" ;; esac; '
        f'[ "$n" -lt {_RETRIES} ] || exit "$rc"; '
        'n=$((n+1)); sleep "$n"; done'
    )


def _send(
    source: Endpoint,
    flags: list[str],
    door: _Door,
    module: str,
    log: Log,
    *,
    timeout: int,
    name: str = "",
    first: str = "",
    accept: int = 0,
) -> str:
    """Run ``first`` and then the sending rsync on the source machine, trying again when the connection drops.

    shortcut: only a copy sent from home survives a drop; another machine's sender is watched over the same
    network, so losing that ends the step. Run it detached if moves back to home keep failing.
    """
    rsync = shlex.join(
        [
            "rsync",
            *flags,
            *_RESUMABLE,
            "--password-file=/tmp/rsync.pass",
            "/from/",
            f"rsync://{USER}@{door.address}:{RSYNC_PORT}/{module}/",
        ]
    )
    script = f'umask 077; {first}printf "%s" "${SECRET_ENV}" > /tmp/rsync.pass; {_retrying(rsync)}'
    return mover(
        [script],
        [(source.place, "/from", True)],
        log,
        shell=True,
        timeout=timeout,
        context=source.context,
        network=True,
        env={SECRET_ENV: door.secret},
        name=name,
        accept=accept,
    )
