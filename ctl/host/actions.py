"""Mu3Lab :: ctl/host/actions.py

WHAT: Small privileged HOST verbs used by the installer: apt repos/packages,
      systemd enable+start, group membership, docker networks. Each function
      logs its exact command first, runs it via ctl/host/privilege.py (fresh sudo
      → pkexec → terminal-command fallback), and returns a structured dict.
WHY:  Splitting verbs (here) from ordering (ctl/install/) keeps every hail-
      mary shell line in ONE auditable place. Nothing here knows about
      docker-vs-tailscale sequencing; it just performs single host mutations.
RUN:  Imported by ctl/install/. Unit-tested with mocked privilege layer —
      no test touches apt/systemd/docker.
DEBUG: Return shape is ALWAYS {"ok", "changed", "log"[, "terminal_command"]}.
      `changed=False` with ok=True means "already so, touched nothing"
      (install.sh-grade idempotency per verb).
"""

from __future__ import annotations

import json as _json
import os as _os
import re as _re
import shlex as _shlex
import shutil as _shutil
import subprocess as _subprocess
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import IO

from ctl.host import job_guard, privilege, process

# The home machine's Docker context: commands for it carry no ``--context``. ``ctl.machines`` names
# it HOME_CONTEXT, but this shared layer sits below ``ctl.machines`` and can't import it.
_HOME_CONTEXT = "default"

# The Docker context a project folder's commands run in, or None to run everything on this computer.
# A hook rather than an import: ``ctl.host`` is the lowest shared layer and ``ctl.machines`` sits above
# it (docs/architecture/workspace.dsl), so ``ctl.engine`` installs the machine registry's answer here.
context_resolver: Callable[[Path], str] | None = None
# Why a context's machine can't be asked now, or "": set the same way. A command for a machine that is off
# fails at once then, instead of waiting for the network to give up.
machine_away: Callable[[str], str] | None = None


def _ok(log_lines: list[str], changed: bool = True, **extra) -> dict:
    """Success envelope (single constructor so the shape can't drift)."""
    return {"ok": True, "changed": changed, "log": log_lines, **extra}


def _fail(log_lines: list[str], **extra) -> dict:
    """Failure envelope (same shape, ok=False)."""
    return {"ok": False, "changed": False, "log": log_lines, **extra}


def user_contexts_dir() -> Path:
    """Where the person's own Docker keeps its contexts (``~/.docker/contexts``, or under ``DOCKER_CONFIG``)."""
    return Path(_os.environ.get("DOCKER_CONFIG") or Path.home() / ".docker") / "contexts"


def _share_contexts(config: Path) -> None:
    """Make ``config/contexts`` the person's own contexts folder, so there is one copy.

    A context made by Mu3Lab then survives a reboot (this folder is temporary, theirs is not), and
    their own ``docker context ls`` shows the same list. Contexts already made in the temporary
    folder are moved over first. Quietly leaves things as they are if the folder can't be linked.
    """
    shared, link = user_contexts_dir(), config / "contexts"
    if shared == link:
        return  # this process already runs with the isolated folder as its Docker folder
    try:
        shared.mkdir(mode=0o700, parents=True, exist_ok=True)
        if link.is_symlink():
            if link.resolve() == shared.resolve():
                return
            link.unlink()
        elif link.exists():
            _shutil.copytree(link, shared, dirs_exist_ok=True)
            _shutil.rmtree(link)
        link.symlink_to(shared, target_is_directory=True)
    except OSError:
        pass


def _docker_config_env() -> dict[str, str]:
    """Isolated DOCKER_CONFIG dir for OUR docker invocations.

    Why: `docker` writes ~/.docker/config.json on first run. When root-run
    and user-run docker mix (worker vs direct), the file ends up root-owned
    and later user runs fail with permission denied (Docker's own docs warn
    about this). A per-uid temp dir keeps both worlds separate. 0700.
    Only its ``contexts`` folder is shared with the person's own Docker (``_share_contexts``).
    """
    import tempfile

    path = Path(tempfile.gettempdir()) / f"mu3lab-docker-cfg-{_os.getuid()}"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    _share_contexts(path)
    return {"DOCKER_CONFIG": str(path)}


def _on_machine(argv: list[str], context: str | None) -> list[str]:
    """``argv`` with ``--context <name>`` right after ``docker``, so it runs on that machine's Docker.

    The home machine (no context, or "default") gets no flag, so its commands stay exactly as they
    were before Mu3Lab knew about machines.
    """
    if context is None or context == _HOME_CONTEXT:
        return argv
    return [argv[0], "--context", context, *argv[1:]]


def _away(argv: list[str]) -> str:
    """Why this command (after ``_on_machine``) can't reach its machine now; "" when it may."""
    return machine_away(argv[2]) if machine_away and argv[1:2] == ["--context"] else ""


def project_context(projdir: Path) -> str | None:
    """The Docker context of the machine a project folder's containers run on; None before the hook is set.

    For code outside this module that observes a project with a Docker command of its own.
    """
    return context_resolver(projdir) if context_resolver else None


def docker_cmd(
    argv: list[str],
    log: Callable[[str], None],
    timeout: int = 300,
    env: dict[str, str] | None = None,
    *,
    context: str | None = None,
) -> tuple[int, str]:
    """Run a docker CLI command with whatever access exists. THE choke point:
    every installer docker invocation flows through here (never raw).

    - live group → direct, as the user.
    - DB-member-only → `sg docker -c` (group added on the fly, no logout;
      `sg` ships in stock Ubuntu's login package; probed, not assumed).
    - neither → (1, message) without executing anything.

    ``context`` names the machine whose Docker runs it; None is this computer.
    """
    argv = _on_machine(argv, context)
    if why := _away(argv):
        return 1, why
    log("$ docker " + " ".join(argv[1:] if argv[:1] == ["docker"] else argv))
    command_env = _docker_config_env()
    if env:
        command_env.update(env)
    command = _docker_invocation(argv)
    if command is None:
        return 1, (
            "docker unavailable: no live group and no DB membership (installer should have added you — report this)"
        )
    return privilege._exec(command, timeout=timeout, env=command_env)


def docker_cmd_stdin(
    argv: list[str],
    data: str,
    log: Callable[[str], None],
    timeout: int = 60,
    *,
    context: str | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, str]:
    """Send private SQL/configuration over stdin without logging its contents."""
    job_guard.checkpoint()
    argv = _on_machine(argv, context)
    if why := _away(argv):
        return 1, why
    log("$ docker " + " ".join(argv[1:] if argv[:1] == ["docker"] else argv))
    command = _docker_invocation(argv)
    if command is None:
        return 1, "docker unavailable: no live group and no DB membership"
    result = process.run(
        command, timeout=timeout, input=data, env={**_os.environ, **_docker_config_env(), **(env or {})}
    )
    if result.status in {"timeout", "not_found", "error"}:
        return 1, result.output
    return result.returncode, result.output


def docker_pipe(
    producer: list[str],
    consumer: list[str],
    log: Callable[[str], None],
    *,
    timeout: int = 3600,
    env: dict[str, str] | None = None,
    context: str | None = None,
) -> tuple[int, str]:
    """Stream one Docker command's output into another's input, without logging what passes.

    For a database dump: from the database's container into a file only root may
    write, and back. Returns the first failure, else the consumer's own output.
    Both sides run on the ``context`` machine, where the app and its data are.
    """
    job_guard.checkpoint()
    producer, consumer = _on_machine(producer, context), _on_machine(consumer, context)
    if why := _away(producer) or _away(consumer):
        return 1, why
    first, second = _docker_invocation(producer), _docker_invocation(consumer)
    if first is None or second is None:
        return 1, "docker unavailable: no live group and no DB membership"
    log(f"$ docker {' '.join(producer[1:])} | docker {' '.join(consumer[1:])}")
    command_env = {**_os.environ, **_docker_config_env(), **(env or {})}
    import tempfile

    with tempfile.TemporaryFile() as errors:
        source = _subprocess.Popen(first, stdout=_subprocess.PIPE, stderr=errors, env=command_env)
        try:
            sink = _subprocess.run(second, stdin=source.stdout, capture_output=True, env=command_env, timeout=timeout)
        except (OSError, _subprocess.TimeoutExpired) as exc:
            source.kill()
            source.wait()
            return 1, f"stopped: {exc}"
        finally:
            if source.stdout:
                source.stdout.close()
        try:
            source.wait(timeout=60)
        except _subprocess.TimeoutExpired:
            source.kill()
            source.wait()
        errors.seek(0)
        failed = errors.read().decode(errors="replace")
    output = (sink.stdout + sink.stderr).decode(errors="replace")
    if source.returncode:
        return source.returncode, failed[-2000:] or "the first command failed"
    return sink.returncode, output


def _docker_invocation(argv: list[str]) -> list[str] | None:
    """Return the direct/``sg`` Docker command without running it.

    Kept separate so streaming and buffered Docker commands use exactly the
    same group-access policy.  It is deliberately internal: callers still go
    through ``docker_cmd`` or ``docker_cmd_stream`` for logging and isolation.
    """
    import getpass as _gp
    import shutil as _sh

    from ctl.host import preflight as _pre

    live_groups = _pre._live_group_names()
    if "docker" in live_groups:
        return argv
    if _sh.which("sg") and _pre._db_has_group(_gp.getuser(), "docker"):
        return ["sg", "docker", "-c", _shlex.join(argv)]
    return None


def docker_argv(argv: list[str], *, context: str | None = None) -> list[str]:
    """Return ``argv`` wrapped for a process that predates its docker group.

    For read-only probes that run their own subprocess (status snapshots,
    capacity checks). The user's systemd services start with the login
    session, so right after install they lack the docker group until the
    next login; ``sg docker`` bridges that gap exactly as ``docker_cmd`` does.
    ``context`` names the machine whose Docker answers; None is this computer.
    """
    argv = _on_machine(argv, context)
    return _docker_invocation(argv) or argv


def docker_cmd_stream(
    argv: list[str],
    log: Callable[[str], None],
    *,
    timeout: int = 300,
    env: dict[str, str] | None = None,
    on_output: Callable[[str], None] | None = None,
    context: str | None = None,
) -> tuple[int, str]:
    """Run a Docker command while forwarding bounded, line-oriented output.

    ``subprocess.run(capture_output=True)`` is appropriate for short probes,
    but makes a first image pull look frozen.  This helper is intentionally
    limited to installer-owned Docker commands.  It never invokes a shell and
    keeps the same group and isolated-DOCKER_CONFIG rules as ``docker_cmd``.
    """
    job_guard.checkpoint()
    argv = _on_machine(argv, context)
    if why := _away(argv):
        return 1, why
    log("$ docker " + " ".join(argv[1:] if argv[:1] == ["docker"] else argv))
    command = _docker_invocation(argv)
    if command is None:
        return 1, (
            "docker unavailable: no live group and no DB membership (installer should have added you — report this)"
        )
    command_env = _docker_config_env()
    if env:
        command_env.update(env)

    def forward(line: str) -> None:
        # Docker progress can be extremely verbose. The runner caps each line
        # and the number logged; the caller gets each line promptly for a
        # useful current-activity indicator.
        log(line)
        if on_output:
            on_output(line)

    result = process.run(command, timeout=timeout, env={**_os.environ, **command_env}, on_line=forward)
    if result.status == "timeout":
        return 124, "docker compose timed out"
    return result.returncode, result.output


_ANSI = _re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# Redrawn many times a second under a terminal; worth showing, not logging.
_PULL_NOISE = ("Downloading", "Extracting", "Waiting", "Verifying Checksum")


def docker_pull(
    image: str,
    log: Callable[[str], None],
    *,
    on_output: Callable[[str], None] | None = None,
    timeout: int = 6 * 3600,
    idle_timeout: int = 300,
    context: str | None = None,
) -> tuple[int, str]:
    """Pull one image, stopping only when the download stalls.

    ``docker pull`` reports bytes downloaded only to a terminal, so it runs
    under ``script`` (util-linux) for a pseudo-terminal. With byte progress
    flowing, ``idle_timeout`` seconds of silence means a stalled download;
    ``timeout`` is just a backstop. Without ``script`` there is no progress
    between layers, so only the backstop applies.
    """
    job_guard.checkpoint()
    argv = _on_machine(["docker", "pull", image], context)
    log("$ " + " ".join(argv))
    tty = _shutil.which("script") is not None
    inner = ["script", "-qfec", _shlex.join(argv), "/dev/null"] if tty else argv
    command = _docker_invocation(inner)
    if command is None:
        return 1, (
            "docker unavailable: no live group and no DB membership (installer should have added you — report this)"
        )

    def forward(raw: str) -> None:
        line = _ANSI.sub("", raw).strip()
        if not line:
            return
        if not any(word in line for word in _PULL_NOISE):
            log(line)
        if on_output:
            on_output(line)

    result = process.run(
        command,
        timeout=timeout,
        idle_timeout=idle_timeout if tty else None,
        split_cr=tty,
        forward_limit=10**9,
        env={**_os.environ, **_docker_config_env()},
        on_line=forward,
    )
    lines = (_ANSI.sub("", line).strip() for line in result.output.splitlines())
    output = "\n".join(line for line in lines if line and not any(word in line for word in _PULL_NOISE))
    if result.status == "timeout":
        if result.stderr.endswith("without any output"):
            return 124, f"{output}\nThe download made no progress for {idle_timeout // 60} minutes.".strip()
        return 124, f"{output}\nThe download did not finish within {timeout // 3600} hours.".strip()
    return result.returncode, output


def docker_cmd_with_stdin(
    argv: list[str], stdin_data: str, log: Callable[[str], None], *, timeout: int = 60, context: str | None = None
) -> tuple[int, str]:
    """Run one installer-owned Docker command with private standard input.

    This is deliberately separate from :func:`docker_cmd`: its input must
    never be reflected in the command log, environment, or returned output.
    It exists for tools such as Authentik's interactive password-reset command
    whose supported interface reads the new value from standard input.
    """
    job_guard.checkpoint()
    argv = _on_machine(argv, context)
    if why := _away(argv):
        return 1, why
    log("$ docker " + " ".join(argv[1:] if argv[:1] == ["docker"] else argv) + "  (private input supplied securely)")
    command = _docker_invocation(argv)
    if command is None:
        return 1, (
            "docker unavailable: no live group and no DB membership (installer should have added you — report this)"
        )
    result = process.run(command, timeout=timeout, input=stdin_data, env={**_os.environ, **_docker_config_env()})
    if result.status == "timeout":
        return 124, "docker command timed out"
    # Callers provide secrets through stdin.  Do not let an unexpected child
    # echo turn a diagnostic into a credential leak.
    output = result.output.replace(stdin_data, "[redacted]") if stdin_data else result.output
    return result.returncode, output


def _compose(projdir: Path, context: str | None = None) -> list[str]:
    """``docker compose`` on the machine the project's containers run on (or on ``context``'s)."""
    return _on_machine(["docker", "compose"], context or project_context(projdir))


def _compose_project_command(projdir: Path, extra_files: list[Path] | None = None) -> list[str]:
    files = [projdir / "docker-compose.yml"]
    record = projdir / "docker-compose.digest.yml"
    if record.is_file():
        files.append(record)
    files.extend(extra_files or [])
    command = _compose(projdir)
    for path in files:
        command.extend(["-f", str(path)])
    return [*command, "--project-directory", str(projdir)]


def compose_argv(projdir: Path, extra_files: list[Path] | None, *args: str) -> list[str]:
    """``docker compose`` for a reviewed project with all its files, then ``args`` (source-owned, never input)."""
    return [*_compose_project_command(projdir, extra_files), *args]


def compose_up(
    projdir: Path,
    log: Callable[[str], None],
    timeout: int = 300,
    env: dict[str, str] | None = None,
    extra_files: list[Path] | None = None,
    wait_timeout: int | None = None,
    recreate: bool = False,
    services: list[str] | tuple[str, ...] | None = None,
    on_output: Callable[[str], None] | None = None,
    build: bool = False,
    remove_orphans: bool = False,
) -> tuple[int, str]:
    """`docker compose up -d` for a project dir, via docker_cmd (sg-aware).

    Uses -f/--project-directory flags instead of cwd= so `sg -c` (single
    string, no shell games beyond one quoted layer) stays exact. Extra files
    are reviewed service-owned overrides, never browser-provided paths.
    """
    argv = [*_compose_project_command(projdir, extra_files), "up", "-d"]
    if recreate:
        argv.append("--force-recreate")
    # Rebuilds images Mu3Lab builds from source (``build:``), so changed build files take effect;
    # Docker's build cache keeps this quick when nothing changed. Release installs have no ``build:``.
    if build:
        argv.append("--build")
    if remove_orphans:
        argv.append("--remove-orphans")
    if wait_timeout is not None:
        argv.extend(["--wait", "--wait-timeout", str(wait_timeout)])
    # Service names are always source-owned curated Compose names.  Keeping
    # this allowlist-shaped helper avoids exposing arbitrary Compose argv to
    # the dashboard while letting first-run stacks start prerequisites before
    # their application health check is meaningful.
    if services:
        if any(not value or not isinstance(value, str) or value.startswith("-") for value in services):
            return 2, "invalid reviewed Compose service selection"
        argv.extend(services)
    if on_output:
        return docker_cmd_stream(argv, log, timeout=timeout, env=env, on_output=on_output)
    return docker_cmd(argv, log, timeout=timeout, env=env)


def compose_config(
    projdir: Path,
    log: Callable[[str], None],
    *,
    env: dict[str, str] | None = None,
    extra_files: list[Path] | None = None,
) -> tuple[int, str]:
    """Validate the same materialized Compose configuration that startup uses."""
    command = [*_compose_project_command(projdir, extra_files), "config", "--quiet"]
    return docker_cmd(command, log, timeout=60, env=env)


def compose_pull(
    projdir: Path,
    log: Callable[[str], None],
    *,
    timeout: int = 1800,
    env: dict[str, str] | None = None,
    extra_files: list[Path] | None = None,
) -> tuple[int, str]:
    """Pull the selected release and accelerator images before startup."""
    command = [*_compose_project_command(projdir, extra_files), "pull"]
    return docker_cmd_stream(command, log, timeout=timeout, env=env)


def compose_images(projdir: Path, log: Callable[[str], None]) -> tuple[int, str]:
    """Return resolved image IDs for audit after a successful curated pull."""
    command = [
        *_compose(projdir),
        "-f",
        str(projdir / "docker-compose.yml"),
        "--project-directory",
        str(projdir),
        "images",
        "--format",
        "json",
    ]
    return docker_cmd(command, log, timeout=60)


def compose_exec(
    projdir: Path,
    service: str,
    argv: list[str],
    log: Callable[[str], None],
    *,
    timeout: int = 300,
    env: dict[str, str] | None = None,
) -> tuple[int, str]:
    """Run a fixed, reviewed command inside one curated Compose service.

    Callers must supply a service name and argument list from source code; no
    browser input reaches this function.  It exists for idempotent model
    preparation without reopening a shell escape hatch in the control plane.
    """
    if not service or not argv or any(not isinstance(value, str) for value in argv):
        return 2, "invalid reviewed compose exec request"
    command = [
        *_compose(projdir),
        "-f",
        str(projdir / "docker-compose.yml"),
        "--project-directory",
        str(projdir),
        "exec",
        "-T",
        service,
        *argv,
    ]
    return docker_cmd(command, log, timeout=timeout, env=env)


def compose_action(
    projdir: Path,
    action: str,
    log: Callable[[str], None],
    *,
    timeout: int = 600,
    env: dict[str, str] | None = None,
    extra_files: list[Path] | None = None,
) -> tuple[int, str]:
    """Run one allowlisted lifecycle verb for a reviewed Compose project."""
    verbs = {
        "start": ["up", "-d"],
        "stop": ["stop"],
        "create": ["create"],
        "restart": ["up", "-d", "--force-recreate"],
    }
    if action not in verbs:
        return 2, "unsupported curated lifecycle action"
    files = [projdir / "docker-compose.yml"]
    digest_override = projdir / "docker-compose.digest.yml"
    if digest_override.is_file():
        files.append(digest_override)
    files += list(extra_files or [])
    command = _compose(projdir)
    for compose_file in files:
        command.extend(["-f", str(compose_file)])
    command.extend(["--project-directory", str(projdir), *verbs[action]])
    return docker_cmd_stream(command, log, timeout=timeout, env=env)


def compose_down(
    projdir: Path,
    log: Callable[[str], None],
    *,
    timeout: int = 300,
    env: dict[str, str] | None = None,
    context: str | None = None,
) -> tuple[int, str]:
    """Remove this curated Compose project's containers and orphans.

    ``context`` names another machine to do it on (a move taking an app down where it must not run).

    Volumes are intentionally not passed to Docker.  Resetting a failed
    installation must remove disposable containers while preserving the
    persistent application data that makes a later retry safe.
    """
    files = [projdir / "docker-compose.yml"]
    digest_override = projdir / "docker-compose.digest.yml"
    if digest_override.is_file():
        files.append(digest_override)
    command = _compose(projdir, context)
    for compose_file in files:
        command.extend(["-f", str(compose_file)])
    command.extend(["--project-directory", str(projdir), "down", "--remove-orphans"])
    rc, output = docker_cmd(command, log, timeout=timeout, env=env)
    if rc == 0 or not _COMPOSE_UNREADABLE.search(output):
        return rc, output
    # The file on disk can stop matching its settings (an app's wiring changed
    # after install); Docker still knows the containers by their project label.
    log("Compose file could not be read; removing the containers by project name.")
    fallback = [*_compose(projdir, context), "-p", _compose_project_name(projdir), "down", "--remove-orphans"]
    return docker_cmd(fallback, log, timeout=timeout, env=env)


_COMPOSE_UNREADABLE = _re.compile(r"error while interpolating|required variable|no such file|not found", _re.I)


def _compose_project_name(projdir: Path) -> str:
    """The project's `name:` line, or Compose's default (the folder's name)."""
    try:
        text = (projdir / "docker-compose.yml").read_text(encoding="utf-8")
    except OSError:
        text = ""
    match = _re.search(r"^name:\s*['\"]?([a-z0-9][a-z0-9_-]*)", text, _re.M)
    return match.group(1) if match else _re.sub(r"[^a-z0-9_-]", "", projdir.name.lower())


def compose_logs(projdir: Path, log: Callable[[str], None], *, tail: int = 120, container: str = "") -> tuple[int, str]:
    """Return bounded logs without accepting paths or arbitrary arguments."""
    bounded = max(20, min(int(tail), 500))
    command = [*_compose(projdir), "-f", str(projdir / "docker-compose.yml")]
    digest_override = projdir / "docker-compose.digest.yml"
    if digest_override.is_file():
        command.extend(["-f", str(digest_override)])
    command.extend(["--project-directory", str(projdir), "logs", "--no-color", "--tail", str(bounded)])
    if container:
        command.append(container)
    return docker_cmd(command, log, timeout=30)


def docker_container_statuses(project: str, *, context: str | None = None) -> tuple[int, str]:
    """Return compact status lines for one Compose project, without logging.

    This is a read-only progress probe.  It deliberately uses Docker labels
    rather than re-evaluating a Compose file, so it works while the project is
    still starting and does not need to receive service environment values.
    It names the project, not its folder, so the caller says which machine runs it.
    """
    return docker_cmd(
        [
            "docker",
            "ps",
            "-a",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--format",
            "{{.Names}}\t{{.Status}}",
        ],
        lambda _line: None,
        timeout=15,
        context=context,
    )


def compose_image_list(
    projdir: Path,
    log: Callable[[str], None],
    *,
    env: dict[str, str] | None = None,
    extra_files: list[Path] | None = None,
) -> tuple[int, list[str]]:
    """Resolved registry images of the selected Compose project, each listed once.

    Services built locally from a Dockerfile have nothing to download.
    """
    command = [*_compose_project_command(projdir, extra_files), "config", "--format", "json"]
    rc, output = docker_cmd(command, log, timeout=60, env=env)
    if rc:
        return rc, []
    try:
        services = _json.loads(output[output.index("{") :]).get("services", {})
    except ValueError:
        return 1, []
    images = [
        str(service["image"]) for service in services.values() if service.get("image") and not service.get("build")
    ]
    return 0, list(dict.fromkeys(images))


def docker_image_present(image: str, *, context: str | None = None) -> bool:
    if not image or any(char.isspace() for char in image):
        return False
    rc, _output = docker_cmd(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image], lambda _line: None, timeout=30, context=context
    )
    return rc == 0


def docker_image_remove(image: str, log: Callable[[str], None], *, context: str | None = None) -> None:
    docker_cmd(["docker", "image", "rm", "--force", image], log, timeout=60, context=context)


def docker_local_images(*, context: str | None = None) -> list[dict]:
    """Registry digests and uncompressed layer ids of every image on one machine."""
    rc, ids = docker_cmd(
        ["docker", "image", "ls", "--quiet", "--no-trunc"], lambda _line: None, timeout=30, context=context
    )
    unique = list(dict.fromkeys(ids.split()))
    if rc or not unique:
        return []
    rc, output = docker_cmd(
        ["docker", "image", "inspect", "--format", "{{json .RepoDigests}} {{json .RootFS.Layers}}", *unique],
        lambda _line: None,
        timeout=60,
        context=context,
    )
    images = []
    for line in output.splitlines() if rc == 0 else []:
        digests, _, layers = line.partition(" ")
        try:
            images.append({"repo_digests": _json.loads(digests) or [], "layers": _json.loads(layers) or []})
        except ValueError:
            continue
    return images


def docker_load_stream(
    write: Callable[[IO[bytes]], None], log: Callable[[str], None], *, timeout: int = 1800, context: str | None = None
) -> tuple[int, str]:
    """Stream an image archive into ``docker load`` on one machine, without a temporary file."""
    job_guard.checkpoint()
    argv = _on_machine(["docker", "load"], context)
    log("$ " + " ".join(argv))
    command = _docker_invocation(argv)
    if command is None:
        return 1, "docker unavailable: no live group and no DB membership"
    result = process.run(command, timeout=timeout, feed=write, env={**_os.environ, **_docker_config_env()})
    if result.status == "timeout":
        return 124, "docker load timed out"
    for line in result.output.splitlines()[-5:]:
        log(line[:500])
    return result.returncode, result.output


def docker_image_digest(image: str, *, context: str | None = None) -> tuple[int, str]:
    """Resolve one manifest-owned image reference to its immutable repo digest."""
    if not image or any(char.isspace() for char in image):
        return 2, "invalid curated image reference"
    return docker_cmd(
        [
            "docker",
            "image",
            "inspect",
            "--format",
            "{{index .RepoDigests 0}}",
            image,
        ],
        lambda _line: None,
        timeout=30,
        context=context,
    )


def apt_update(log: Callable[[str], None]) -> dict:
    """`apt-get update`. Always runs (cheap, makes installs deterministic)."""
    lines: list[str] = []
    res = privilege.run_privileged(["apt-get", "update"], lines.append)
    if res.get("need_terminal"):
        return _fail(lines, terminal_command=res["terminal_command"])
    if not res["ok"]:
        lines.append("apt-get update failed; fix sources and retry.")
        return _fail(lines)
    return _ok(lines)


def apt_install(packages: list[str], log: Callable[[str], None]) -> dict:
    """`apt-get install -y <packages>`. Non-empty list required."""
    lines: list[str] = []
    if not packages:
        return _fail([*lines, "apt_install called with empty package list"])
    res = privilege.run_privileged(["apt-get", "install", "-y", *packages], lines.append)
    if res.get("need_terminal"):
        return _fail(lines, terminal_command=res["terminal_command"])
    if not res["ok"]:
        lines.append(f"install failed for: {' '.join(packages)}")
        return _fail(lines)
    return _ok(lines)


def fetch_url(url: str, dest: Path, log: Callable[[str], None], mode: int = 0o644) -> dict:
    """Download a repo GPG key with urllib (no curl dependency) as the USER.

    Writes only under `dest`'s existing parent; keyring dirs (/etc/apt/...)
    are created by write_root_file() below (privileged). Pure-Python fetch
    keeps the bootstrap curl-free.
    """
    lines: list[str] = []
    try:
        with urllib.request.urlopen(url, timeout=30) as resp:
            data = resp.read()
    except OSError as exc:
        return _fail([*lines, f"download failed: {url}: {exc}"])
    try:
        dest.write_bytes(data)
        dest.chmod(mode)
    except OSError as exc:
        return _fail([*lines, f"cannot write {dest}: {exc}"])
    lines.append(f"downloaded {len(data)} bytes: {url} -> {dest}")
    return _ok(lines)


def write_root_file(path: str, content: str, log: Callable[[str], None], mode: str = "644") -> dict:
    """Write a root-owned TEXT file (apt .list) as root. See write_root_bytes
    for binary payloads (GPG keys). Content travels via staged files, never
    on a command line.
    """
    return write_root_bytes(path, content.encode("utf-8"), log, mode=mode)


def write_root_bytes(path: str, data: bytes, log: Callable[[str], None], mode: str = "644") -> dict:
    """Write a root-owned BINARY file (repo GPG keys) as root.

    APT's ``.gpg`` keyring format is binary, while the official repository
    endpoints serve ASCII-armored keys.  Dearmor those inputs before staging;
    merely copying an armored key into a ``.gpg`` file makes APT silently
    ignore the key and produces a misleading NO_PUBKEY error.  Staging and
    conversion happen as the user; only the final copy and chmod are elevated.
    """
    lines: list[str] = []
    import tempfile

    tmpdir = Path(tempfile.mkdtemp(prefix="mu3lab-"))
    tmpdir.chmod(0o700)
    staged = tmpdir / "payload"
    if Path(path).suffix == ".gpg" and data.lstrip().startswith(b"-----BEGIN PGP PUBLIC KEY BLOCK-----"):
        armored = tmpdir / "payload.asc"
        binary = tmpdir / "payload.gpg"
        armored.write_bytes(data)
        gnupg_home = tmpdir / "gnupg"
        gnupg_home.mkdir(mode=0o700)
        try:
            proc = process.completed(
                ["gpg", "--batch", "--yes", "--dearmor", "--output", str(binary), str(armored)],
                capture_output=True,
                text=True,
                timeout=30,
                env={**_os.environ, "GNUPGHOME": str(gnupg_home)},
            )
        except (OSError, _subprocess.TimeoutExpired) as exc:
            return _fail([f"could not dearmor GPG key for {path}: {exc}"])
        if proc.returncode != 0 or not binary.is_file():
            detail = (proc.stderr or proc.stdout or "gpg dearmor failed").strip()
            return _fail([f"could not dearmor GPG key for {path}: {detail}"])
        staged.write_bytes(binary.read_bytes())
        lines.append(f"dearmored ASCII key for {path}")
    else:
        staged.write_bytes(data)
    lines.append(f"staged {len(data)} bytes for {path}")
    # Some systems have no /usr/local/libexec (or another target folder) until something makes it.
    folder = privilege.run_privileged(["mkdir", "-p", str(Path(path).parent)], lines.append)
    if folder.get("need_terminal") or not folder["ok"]:
        lines.append(f"could not make the folder for {path}")
        return _fail(lines, **({"terminal_command": folder["terminal_command"]} if folder.get("need_terminal") else {}))
    cp = privilege.run_privileged(["cp", str(staged), path], lines.append)
    if cp.get("need_terminal") or not cp["ok"]:
        lines.append(f"could not place {path}")
        return _fail(lines, **({"terminal_command": cp["terminal_command"]} if cp.get("need_terminal") else {}))
    ch = privilege.run_privileged(["chmod", mode, path], lines.append)
    if not ch["ok"] and not ch.get("need_terminal"):
        return _fail(lines)
    if ch.get("need_terminal"):
        return _fail(lines, terminal_command=ch["terminal_command"])
    return _ok(lines)


def remove_root_file(path: str, log: Callable[[str], None]) -> dict:
    """Remove one installer-owned file through the normal privilege boundary.

    This is intentionally narrower than cleaning an APT directory.  It lets
    a fresh reinstall repair stale Mu3Lab repository definitions whose keys
    were removed, without touching unrelated user repositories.
    """
    lines: list[str] = []
    res = privilege.run_privileged(["rm", "-f", path], lines.append)
    if res.get("need_terminal"):
        return _fail(lines, terminal_command=res["terminal_command"])
    return _ok(lines) if res["ok"] else _fail(lines)


def systemctl_enable_now(unit: str, log: Callable[[str], None], user_scope: bool = False) -> dict:
    """`systemctl enable --now <unit>` (system scope) or --user variant."""
    lines: list[str] = []
    if user_scope:
        rc, out = privilege._exec(["systemctl", "--user", "enable", "--now", unit])
        lines.append(f"$ systemctl --user enable --now {unit}")
        lines.append(out or f"(exit {rc})")
        if rc != 0:
            return _fail(lines)
        return _ok(lines)
    res = privilege.run_privileged(["systemctl", "enable", "--now", unit], lines.append)
    if res.get("need_terminal"):
        return _fail(lines, terminal_command=res["terminal_command"])
    if not res["ok"]:
        return _fail(lines)
    return _ok(lines)


def ensure_system_group(group: str, log: Callable[[str], None]) -> dict:
    """`groupadd --system <group>` only when the group is missing.

    changed=False means it already existed. Package installs normally create
    the docker group, but an upgrade-in-place never re-creates one that was
    deleted later (e.g. by an uninstall whose package purge didn't finish).
    """
    import grp as _grp

    try:
        _grp.getgrnam(group)
        return _ok([f"group {group} already exists"], changed=False)
    except KeyError:
        pass
    lines: list[str] = []
    res = privilege.run_privileged(["groupadd", "--system", group], lines.append)
    if res.get("need_terminal"):
        return _fail(lines, terminal_command=res["terminal_command"])
    if not res["ok"]:
        return _fail(lines)
    return _ok(lines, changed=True)


def systemctl_restart(units: list[str], log: Callable[[str], None]) -> dict:
    """`systemctl restart <units...>` (system scope); also starts failed units."""
    lines: list[str] = []
    res = privilege.run_privileged(["systemctl", "restart", *units], lines.append)
    if res.get("need_terminal"):
        return _fail(lines, terminal_command=res["terminal_command"])
    if not res["ok"]:
        return _fail(lines)
    return _ok(lines)


def usermod_add_group(user: str, group: str, log: Callable[[str], None]) -> dict:
    """`usermod -aG <group> <user>` (append-only, never replaces groups)."""
    lines: list[str] = []
    res = privilege.run_privileged(["usermod", "-aG", group, user], lines.append)
    if res.get("need_terminal"):
        return _fail(lines, terminal_command=res["terminal_command"])
    if not res["ok"]:
        return _fail(lines)
    return _ok(lines, changed=True)


def docker_network_create(
    name: str, log: Callable[[str], None], internal: bool = False, *, context: str | None = None
) -> dict:
    """`docker network create [--internal] <name>`, sg-aware via docker_cmd.

    Unprivileged by design (relies on group membership OR the sg fallback,
    both handled inside docker_cmd) — never needs the pkexec worker.
    """
    argv = ["docker", "network", "create"] + (["--internal"] if internal else []) + [name]
    rc, out = docker_cmd(argv, log, context=context)
    lines = [out or f"(exit {rc})"]
    if rc != 0:
        return _fail(lines)
    return _ok(lines)


def tailscale_serve(port: int, loopback_port: int, log: Callable[[str], None]) -> dict:
    """Publish one registry-owned loopback listener through Tailscale Serve."""
    if not (1 <= int(port) <= 65535 and 1 <= int(loopback_port) <= 65535):
        return _fail(["invalid curated Tailscale route"])
    argv = ["tailscale", "serve", "--bg", f"--https={int(port)}", f"http://127.0.0.1:{int(loopback_port)}"]
    return _tailscale_serve(argv, "Private HTTPS route published.", "publish", log)


def tailscale_serve_off(port: int, log: Callable[[str], None]) -> dict:
    """Stop publishing one registry-owned Tailscale HTTPS port."""
    if not 1 <= int(port) <= 65535:
        return _fail(["invalid curated Tailscale route"])
    argv = ["tailscale", "serve", f"--https={int(port)}", "off"]
    return _tailscale_serve(argv, "Private HTTPS route removed.", "remove", log, absent_ok=True)


def _tailscale_serve(
    argv: list[str], success: str, verb: str, log: Callable[[str], None], *, absent_ok: bool = False
) -> dict:
    # Tailscale can delegate Serve configuration to the dashboard operator
    # (`tailscale set --operator=<user>`). Try that supported unprivileged path
    # first so a background worker does not invoke a polkit dialog needlessly.
    try:
        direct = process.completed(argv, capture_output=True, text=True, timeout=60)
        direct_output = (direct.stdout + direct.stderr).strip()
        # Removing a port that is already gone is the goal, not a failure.
        if direct.returncode == 0 or (absent_ok and "does not exist" in direct_output.lower()):
            log(direct_output or success)
            return _ok([success], changed=True)
        log(direct_output or f"(exit {direct.returncode}, no output)")
    except (OSError, _subprocess.TimeoutExpired) as exc:
        log(str(exc))
    result = privilege.run_privileged(argv, log, timeout=60)
    if result.get("need_terminal"):
        return _fail(
            ["Tailscale Serve requires an administrator command."], terminal_command=result["terminal_command"]
        )
    return (
        _ok([success], changed=True)
        if result.get("ok")
        else _fail([f"Tailscale Serve could not {verb} the curated route."])
    )


def ensure_runtime_layout(root: Path, user: str, log: Callable[[str], None]) -> dict:
    """Create the approved /srv layout with private operator-owned state.

    The root itself belongs to root and the operator's group may write in it: moving home to another
    machine puts folders beside `state/` and swaps them by renaming (ctl/machines/core_move.open_root).
    """
    lines: list[str] = []
    paths = [root, root / "data", root / "media", root / "backups", root / "state", root / "projects"]
    # Media libraries are read by app containers running as other users.
    modes = {root: "0770", root / "state": "0700", root / "media": "0755"}
    for path in paths:
        res = privilege.run_privileged(["install", "-d", "-m", modes.get(path, "0750"), str(path)], lines.append)
        if res.get("need_terminal"):
            return _fail(lines, terminal_command=res["terminal_command"])
        if not res["ok"]:
            return _fail(lines)
    root_owner = privilege.run_privileged(["chown", f"root:{user}", str(root)], lines.append)
    if root_owner.get("need_terminal"):
        return _fail(lines, terminal_command=root_owner["terminal_command"])
    if not root_owner["ok"]:
        return _fail(lines)
    owned = [str(path) for path in paths[1:]]
    res = privilege.run_privileged(["chown", "-R", f"{user}:{user}", *owned], lines.append)
    if res.get("need_terminal"):
        return _fail(lines, terminal_command=res["terminal_command"])
    return _ok(lines) if res["ok"] else _fail(lines)
