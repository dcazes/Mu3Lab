"""One app's generated Compose project, and every Docker command Mu3Lab runs against it.

The file set is decided here and nowhere else: the app's ``docker-compose.yml``,
the per-machine release record (``docker-compose.digest.yml``), the GPU override
for this computer (``docker-compose.<nvidia|amd>.yml``) and any first-start
overrides a rule adds. Commands go through ``ctl.host.actions`` so they share its
Docker-group handling, logging and cancellation checks.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ctl.host import actions
from ctl.tasks.jobs import redact

Log = Callable[[str], None]
RELEASE_RECORD = "docker-compose.digest.yml"
MARKER_OUTPUT = "MU3LAB_OUTPUT "
MARKER_ERROR = "MU3LAB_ERROR "
# An app's optional part (qBittorrent's VPN): docker-compose.option-<name>.yml, used while the
# app's setting MU3LAB_OPTION_<NAME> is on.
OPTION_PREFIX = "docker-compose.option-"


def option_env(path: Path) -> str:
    """The setting that switches on the optional part in ``path``."""
    name = path.name.removeprefix(OPTION_PREFIX).removesuffix(".yml")
    return "MU3LAB_OPTION_" + name.upper().replace("-", "_")


# Libraries moved to another drive, bound where the app's own files expect them (ctl/drives/libraries.py).
LIBRARIES_FILE = "docker-compose.libraries.yml"


def option_files(directory: Path) -> list[Path]:
    """The optional parts switched on in this project's settings (its ``.env``)."""
    from ctl.store.env_secrets import read_runtime_env

    candidates = sorted(directory.glob(OPTION_PREFIX + "*.yml"))
    if not candidates:
        return []
    env = read_runtime_env(directory / ".env")
    return [path for path in candidates if env.get(option_env(path), "").lower() in {"true", "1", "yes", "on"}]


@dataclass(frozen=True)
class ScriptResult:
    ok: bool
    outputs: dict[str, str] = field(default_factory=dict)
    error: str = ""
    raw: str = ""


def parse_script_output(output: str) -> tuple[dict[str, str], str]:
    """Collect ``MU3LAB_OUTPUT key=value`` lines and the first ``MU3LAB_ERROR`` message."""
    outputs: dict[str, str] = {}
    error = ""
    for line in output.splitlines():
        if line.startswith(MARKER_OUTPUT):
            key, _, value = line.removeprefix(MARKER_OUTPUT).partition("=")
            if key.strip() and value and "\r" not in value:
                outputs[key.strip()] = value.strip()
        elif MARKER_ERROR in line and not error:
            error = line.split(MARKER_ERROR, 1)[1].strip()
    return outputs, error


@dataclass(frozen=True)
class Compose:
    directory: Path
    gpu_mode: str = "cpu"

    @property
    def file(self) -> Path:
        return self.directory / "docker-compose.yml"

    def files(self, extra: Sequence[Path] = ()) -> list[Path]:
        files = [self.file]
        if (self.directory / RELEASE_RECORD).is_file():
            files.append(self.directory / RELEASE_RECORD)
        gpu = self.directory / f"docker-compose.{self.gpu_mode}.yml"
        if self.gpu_mode != "cpu" and gpu.is_file():
            files.append(gpu)
        files.extend(option_files(self.directory))
        # A caller's extras may already name an optional part; Compose gets each file once.
        files.extend(path for path in extra if path not in files)
        # Last, so a library on another drive wins over every file above (ctl/drives/libraries.py).
        libraries = self.directory / LIBRARIES_FILE
        if libraries.is_file() and libraries not in files:
            files.append(libraries)
        return files

    def overrides(self, extra: Sequence[Path] = ()) -> list[Path]:
        """Everything layered on the main file (what ``actions`` calls extra files)."""
        return [path for path in self.files(extra) if path.name not in ("docker-compose.yml", RELEASE_RECORD)]

    def validate(self, log: Log) -> tuple[int, str]:
        return actions.compose_config(self.directory, log, extra_files=self.overrides())

    def up(
        self,
        log: Log,
        *,
        wait_seconds: int | None,
        recreate: bool = False,
        services: Sequence[str] = (),
        env: dict[str, str] | None = None,
        extra: Sequence[Path] = (),
        build: bool = False,
    ) -> tuple[int, str]:
        timeout = (wait_seconds or 0) + 300
        return actions.compose_up(
            self.directory,
            log,
            timeout=timeout,
            env=env,
            extra_files=self.overrides(extra),
            wait_timeout=wait_seconds,
            recreate=recreate,
            services=list(services) or None,
            build=build,
        )

    def down(self, log: Log) -> tuple[int, str]:
        return actions.compose_down(self.directory, log)

    def action(self, verb: str, log: Log, env: dict[str, str] | None = None) -> tuple[int, str]:
        return actions.compose_action(self.directory, verb, log, env=env, extra_files=self.overrides())

    def exec(self, service: str, argv: Sequence[str], log: Log, *, timeout: int = 300) -> tuple[int, str]:
        return actions.compose_exec(self.directory, service, list(argv), log, timeout=timeout)

    def run_script(
        self,
        service: str,
        interpreter: Sequence[str],
        script: str,
        log: Log,
        *,
        args: Sequence[str] = (),
        timeout: int = 300,
    ) -> ScriptResult:
        """Pipe ``script`` into ``interpreter`` inside a running container.

        The script travels on standard input, so it never appears in a command
        line or log; only its ``MU3LAB_OUTPUT``/``MU3LAB_ERROR`` lines are kept.
        """
        argv = ["docker", "compose"]
        for path in self.files():
            argv.extend(["-f", str(path)])
        argv.extend(["--project-directory", str(self.directory), "exec", "-T", service, *interpreter, *args])
        rc, output = actions.docker_cmd_with_stdin(argv, script, lambda _line: None, timeout=timeout)
        outputs, error = parse_script_output(output)
        if rc and not error:
            error = "the setup script inside the app did not finish"
        if rc:
            log(f"Setup script in {service} stopped: {redact(error)}")
        return ScriptResult(ok=rc == 0 and not error, outputs=outputs, error=error, raw=output)
