"""Admit only the installing owner until they have signed in, then the whole household.

Some apps (Actual Budget) make the first person who signs in through Authentik
their owner. Until the installing owner has, Authentik admits only them (the
username in ``env`` is written into the app's Authentik policy). A read-only
query against the app's own database, kept in the manifest, says when they
have; the guard is then lifted and the sign-in re-registered.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ctl.drives import transfer
from ctl.engine.hooks import HookContext
from ctl.host.runtime import RuntimePaths
from ctl.rules import Params, Rule, register
from ctl.store.workflows import JobIdentity

if TYPE_CHECKING:
    from ctl.manifest.catalog import App


class OwnerSignedIn(Params):
    sqlite: str  # database file under the app's data folder
    query: str  # returns a row once the owner has signed in; binds :username and :now


class InitialOwnerGuardParams(Params):
    env: str = "MU3LAB_INITIAL_OWNER_USERNAME"
    owner_signed_in: OwnerSignedIn


def _copy_here(ctx: HookContext, database: Path, scratch: Path) -> Path:
    """The database's folder, copied from the app's machine into ``scratch`` here, where it can be queried; returns the file.

    Only this one folder is copied, and ``scratch`` is made readable and writable for this user (SQLite
    needs to write beside a database it reads, while the app that owns it is running).
    """
    assert ctx.facts is not None and ctx.facts.elsewhere is not None
    transfer.copy(
        transfer.Endpoint(ctx.facts.elsewhere, database.parent), transfer.Endpoint(None, scratch), ctx.log, final=False
    )
    transfer.mover(["chmod -R a+rwX /copy"], [(scratch, "/copy", False)], ctx.log, shell=True)
    return scratch / database.name


@register
class InitialOwnerGuard(Rule):
    name = "initial_owner_guard"
    Params = InitialOwnerGuardParams
    summary = "Admits only the installing owner until they have signed in once."
    params: InitialOwnerGuardParams

    @property
    def needs_owner(self) -> bool:
        return True

    def prepare_env(
        self, app: App, env: dict[str, str], owner: JobIdentity | None, paths: RuntimePaths | None = None
    ) -> None:
        # Set once on the first install; "" afterwards means the guard was lifted.
        if self.params.env not in env and owner:
            env[self.params.env] = owner["username"]

    def periodic(self, ctx: HookContext) -> str:
        username = ctx.env().get(self.params.env, "")
        if not username or ctx.facts is None:
            return ""
        database = ctx.facts.paths.data / ctx.app.manifest.data_folder / self.params.owner_signed_in.sqlite
        scratch = ctx.facts.paths.state / f"owner-check-{ctx.app.id}"
        elsewhere = ctx.facts.elsewhere
        if elsewhere and elsewhere.state != "on":
            return ""  # asked again when it is
        try:
            if elsewhere:  # the database is on that machine's disk
                database = _copy_here(ctx, database, scratch)
            with sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=5) as connection:
                row = connection.execute(
                    self.params.owner_signed_in.query, {"username": username, "now": int(time.time())}
                ).fetchone()
        except (OSError, sqlite3.Error, transfer.TransferError):
            return ""
        finally:
            if elsewhere:
                transfer.delete(transfer.Endpoint(None, scratch), ctx.log)
        if not row:
            return ""
        ctx.set_env({self.params.env: ""})
        try:
            ctx.reregister_sign_in()
        except Exception:
            ctx.set_env({self.params.env: username})
            raise
        return f"{ctx.app.manifest.name} is now open to the whole household."
