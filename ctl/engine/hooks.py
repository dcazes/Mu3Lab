"""What a rule or an app's own ``hooks.py`` may see and do during an install.

Install steps call shared rules (``ctl.rules``) and, for the few things only
one app does, that app's ``apps/<id>/hooks.py``. Both receive a ``HookContext``:
the app, its project, its Compose commands, the installing owner, a logger,
``fail()`` to stop the install with a plain-language reason, and
``needs_setup()`` when the owner still has a choice to make before the app can
be used.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from ctl.engine.compose import Compose, ScriptResult
from ctl.host.runtime import RuntimePaths
from ctl.store.env_secrets import read_runtime_env, runtime_env_text
from ctl.store.secret_file import write_atomic
from ctl.store.secrets import SecretStore
from ctl.store.workflows import JobIdentity

if TYPE_CHECKING:
    from ctl.engine.project import Facts
    from ctl.manifest.catalog import App

Log = Callable[[str], None]


class StepFailed(Exception):
    """Stops an install at one stage with a stable code and a message for people."""

    def __init__(self, stage: str, code: str, message: str) -> None:
        super().__init__(message)
        self.stage, self.code, self.message = stage, code, message


class SetupNeeded(StepFailed):
    """The app installs, but the owner must make a choice before it starts; the message says which."""


@dataclass
class StartPlan:
    """How the app's containers start the first time in this install.

    Rules adjust it: start only some containers first, add a first-start
    override file and its private values, or skip Compose's health wait until
    a setup step has run. After the start hooks, the engine starts everything
    else and drops first-start overrides.
    """

    services: list[str] = field(default_factory=list)
    extra_files: list[Path] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    wait: bool = True

    @property
    def needs_final_start(self) -> bool:
        return bool(self.services or self.extra_files or self.env or not self.wait)


@dataclass
class HookContext:
    app: App
    project: Path
    compose: Compose
    log: Log
    stage: Callable[[str, str], None]
    owner: JobIdentity | None = None
    facts: Facts | None = None
    # Rewrite the project's settings and template files from the manifest.
    rerender: Callable[[], None] = lambda: None
    # Re-register this app's sign-in with Authentik after its settings change.
    reregister_sign_in: Callable[[], None] = lambda: None
    notes: dict[str, Any] = field(default_factory=dict)

    @property
    def env_path(self) -> Path:
        return self.project / ".env"

    def env(self) -> dict[str, str]:
        return read_runtime_env(self.env_path)

    def set_env(self, values: dict[str, str]) -> bool:
        """Merge values into the project's private settings; True when anything changed."""
        paths = self.facts.paths if self.facts else RuntimePaths(self.project.parent.parent)
        store = SecretStore(paths)
        for name, value in values.items():
            store.put("app:" + self.app.id, "env:" + name, value)
        current = self.env()
        merged = current | values
        if merged == current:
            return False
        # The store above is canonical; this publishes the same values now.
        write_atomic(self.env_path, runtime_env_text(merged).encode())
        return True

    def fail(self, stage: str, code: str, message: str) -> NoReturn:
        raise StepFailed(stage, code, message)

    def needs_setup(self, stage: str, code: str, message: str) -> NoReturn:
        raise SetupNeeded(stage, code, message)

    def run_script(
        self,
        service: str,
        script: str,
        interpreter: Sequence[str],
        *,
        args: Sequence[str] = (),
        timeout: int = 300,
        folder: Path | None = None,
    ) -> ScriptResult:
        """Run a script kept in the app's folder (or ``folder``) inside one of its containers."""
        source = (folder or self.app.folder) / script
        return self.compose.run_script(
            service, interpreter, source.read_text(encoding="utf-8"), self.log, args=args, timeout=timeout
        )


class NotYet(RuntimeError):
    """A step that must wait: the person has no account in the app yet (they haven't opened it)."""


class AppHooks:
    """Steps only one app needs. Every method is optional and does nothing by default."""

    # What one person keeps in this app, in a few plain words ("Photos and videos, with their albums"):
    # an app that sets it exports, deletes and restores it (export_person and the rest). Empty: nothing
    # of anyone's own. ``shared_data``: what the household keeps here together, which stays when
    # someone leaves ("The household's inventory").
    person_data = ""
    shared_data = ""
    # What one person keeps here that no server can read, because only their own password unlocks it
    # (a password vault): the export says so, so they can save it themselves first.
    locked_data = ""

    def bootstrap_account(self, ctx: HookContext) -> str:
        """Create the owner's account through the app's own API; return a sentence for the job log."""
        return ""

    def after_healthy(self, ctx: HookContext) -> None:
        """Finish app-specific setup once its health check passes."""
        return None

    def periodic(self, ctx: HookContext) -> str:
        """Keep up settings people can add to in the app itself (runs every few minutes while installed).

        Return a line for the worker log when something changed, else "". Raise ``StepFailed``,
        ``OSError`` or ``ValueError`` to defer it to the next pass.
        """
        return ""

    def sync_people(self, ctx: HookContext, people: list[dict[str, Any]]) -> None:
        """Give each person with ``member`` set an account, and close everyone else's (rule per_person_logins).

        Raise ``StepFailed`` or a ``RuntimeError`` with a safe sentence when the app refuses.
        """
        return None

    def connector_credentials(self, app: App, connector_id: str, paths: RuntimePaths) -> dict[str, str]:
        """Mint a connector's credentials through the app's API (connector ``provision_hook``).

        Returns ``{credential key: value}``; raise ``RuntimeError`` with a safe sentence when the app refuses.
        """
        raise RuntimeError(f"{app.manifest.name} cannot create this chat credential.")

    def person_connector_credentials(
        self, app: App, connector_id: str, person: dict[str, str], paths: RuntimePaths
    ) -> dict[str, str]:
        """One person's own credential for a ``per_person`` connector with ``provision_hook``.

        ``person`` has ``username``, ``email`` and ``name``. Returns ``{credential key: value}``;
        raise ``RuntimeError`` with a safe sentence while the person has no account in the app yet.
        """
        raise RuntimeError(f"{app.manifest.name} cannot create a personal chat credential.")

    def person_folder(self, app: App, username: str, paths: RuntimePaths) -> Path | None:
        """The files app only: where one person's own files are on the host, by their username there.

        Importers read an export the person put in their files (ctl/imports). None: not a files app.
        """
        return None

    def run_import(
        self, ctx: HookContext, import_id: str, files: Path, names: list[str], person: dict[str, str]
    ) -> str:
        """Bring in an export declared in ``imports:``: ``names`` are the export's files, relative to
        ``files`` (the person's own files on the host, as ``person_folder`` gives them). ``person`` has
        ``email``, ``username`` (their files app username) and ``name``. Returns what arrived, in a
        sentence; raise ``RuntimeError`` with a safe sentence when it cannot be done."""
        raise RuntimeError(f"{ctx.app.manifest.name} has no importer called {import_id}.")


    # Leaving for good (ctl/household/departures.py). ``person`` has ``email``, ``username`` (Mu3Lab's),
    # ``name`` and ``uid``; ``folder`` is this app's own folder in the export, on the host, written
    # and read as the desktop login. Each returns what was done, in a sentence, and raises
    # ``RuntimeError`` with a safe sentence when it cannot be done.

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        """Copy everything ``person`` keeps here into ``folder``, in a form ``restore_person`` reads back."""
        raise RuntimeError(f"{ctx.app.manifest.name} can't export a person's data yet.")

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        """Delete ``person``'s account here and everything in it. Nothing there is fine: say so."""
        raise RuntimeError(f"{ctx.app.manifest.name} can't delete a person's data yet.")

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        """Put back what ``export_person`` wrote, into ``person``'s account here (a new one, with a new id).
        Raise ``NotYet`` while they have no account here yet; it is tried again later."""
        raise RuntimeError(f"{ctx.app.manifest.name} can't restore a person's data yet.")


def load_app_hooks(app: App) -> AppHooks:
    """Import ``apps/<id>/hooks.py`` by path; an app without one gets the empty defaults."""
    path = app.folder / "hooks.py"
    if not path.is_file():
        return AppHooks()
    spec = importlib.util.spec_from_file_location(f"mu3lab_app_hooks_{app.id.replace('-', '_')}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    hooks = getattr(module, "Hooks", None)
    if not isinstance(hooks, type) or not issubclass(hooks, AppHooks):
        raise ImportError(f"{path} must define class Hooks(AppHooks)")
    return hooks()
