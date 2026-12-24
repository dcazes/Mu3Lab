"""Persistent control-plane configuration and installation projections.

This module owns data that describes *what Mu3Lab believes is installed*.
Docker remains the runtime source of truth, while these records make jobs,
configuration, and recovery deterministic across dashboard/worker restarts.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ctl.host import job_guard
from ctl.host.runtime import RuntimePaths
from ctl.store import db, owners

COMPUTE_MODES = frozenset({"auto", "cpu", "nvidia", "amd"})
# Home follows the power (docs/multi-machine-plan.md, 16.4): the settings and the values each may take.
HOME_SETTINGS: dict[str, tuple[Any, ...]] = {
    "copy_every": ("15m", "daily", "move_only", "weekly", "6h", "hourly"),
    "hand_back": ("ask", "auto"),
    "stand_in_after_minutes": (30, 5, 15, 60),
    "stand_in_start": ("auto", "ask"),
    "move_before_turn_off": ("always", "ask", "never"),
}
# Standing in by itself needs a fresh copy: nobody is there to judge how old it is.
FRESH_COPIES = frozenset({"15m", "hourly"})
HOME_REASONS = ("install", "move", "stand_in", "hand_back")
INSTALL_STATES = frozenset(
    {
        "not_installed",
        "config_required",
        "queued",
        "installing",
        "starting",
        "verifying",
        "uninstalling",
        "running",
        "stopped",
        "degraded",
        "failed",
    }
)
MCP_STATES = frozenset(
    {
        "unavailable",
        "disabled",
        "prepared",
        "starting",
        "live",
        "degraded",
        "authentication_required",
        "incompatible",
        "failed",
        "stopped",
    }
)
INITIALIZATION_STATES = frozenset(
    {
        "not_required",
        "pending",
        "initializing",
        "awaiting_user",
        "ready",
        "existing_account",
        "failed",
    }
)
PROVIDER_STATES = frozenset(
    {"saved", "verifying", "verified", "degraded", "disabled", "removing", "unsupported_legacy"}
)
IDENTITY_MODES = frozenset({"native_oidc", "trusted_header", "proxy_gate", "local", "none"})
IDENTITY_STATES = frozenset(
    {
        "unconfigured",
        "configuring",
        "migration_required",
        "ready",
        "degraded",
        "unsupported",
    }
)
# A machine's states, power habits and icons (docs/multi-machine-plan.md). They live here, the lower
# layer, so validation needs no import from ctl.machines, which re-exports them. The states must match
# the CHECK in migrations/0011_machines.sql.
MACHINE_STATES = ("joining", "on", "going_to_sleep", "asleep", "waking", "offline", "updating", "leaving")
MACHINE_POWER = ("always_on", "sleeps")
MACHINE_ICONS = ("server", "desktop", "laptop", "box", "cpu", "drive", "games", "power")
# The columns set_machine may change. Only these names are ever put into its SQL; id and role never
# change there, and state has set_machine_state so state_since stays right.
_MACHINE_FIELDS = frozenset(
    {
        "name",
        "icon",
        "power",
        "idle_minutes",
        "wake_for_backups",
        "keep_awake_until",
        "node_id",
        "tailnet_ip",
        "dns_name",
        "ssh_user",
        "lan_ip",
        "lan_mac",
        "lan_iface",
        "lan_cidr",
        "facts_json",
        "agent_version",
        "last_seen",
        "last_wake_seconds",
        "can_stand_in",
        "standby_copy_at",
        "standby_copy_fingerprint",
        "standby_copy_generation",
    }
)
# The values set_machine accepts for columns with a fixed list.
_MACHINE_CHOICES = {"icon": MACHINE_ICONS, "power": MACHINE_POWER}
# A member who asked to wake a machine can ask again after this long without an answer.
WAKE_ASK_AGAIN = timedelta(minutes=15)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class RevisionConflict(ValueError):
    """The configuration changed since the caller read it."""

    def __init__(self, current: int) -> None:
        super().__init__("This configuration was changed by someone else; reload it and try again.")
        self.current = current


class ControlState:
    """SQLite-backed settings, service installation, and MCP runtime state."""

    def __init__(self, database: Path) -> None:
        self.database = database

    @classmethod
    def runtime(cls, paths: RuntimePaths = RuntimePaths()) -> ControlState | None:
        if not paths.runtime.is_dir():
            return None
        return cls(db.database(paths))

    def _connect(self) -> sqlite3.Connection:
        return db.connect(self.database)

    def system_config(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value_json, updated_at, updated_by FROM system_config WHERE key = ?",
                ("compute_mode",),
            ).fetchone()
        if not row:
            return {"compute_mode": "auto", "updated_at": "", "updated_by": ""}
        try:
            value = json.loads(row["value_json"])
        except (TypeError, ValueError):
            value = "auto"
        return {
            "compute_mode": value if value in COMPUTE_MODES else "auto",
            "updated_at": row["updated_at"],
            "updated_by": row["updated_by"],
        }

    def set_compute_mode(self, mode: str, actor: str) -> dict[str, Any]:
        if mode not in COMPUTE_MODES:
            raise ValueError("compute_mode must be auto, cpu, nvidia, or amd")
        if not actor:
            raise ValueError("actor is required")
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO system_config (key, value_json, updated_at, updated_by)
                VALUES ('compute_mode', ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json,
                    updated_at = excluded.updated_at, updated_by = excluded.updated_by
            """,
                (json.dumps(mode), now, actor),
            )
        return {"compute_mode": mode, "updated_at": now, "updated_by": actor}

    def home_settings(self) -> dict[str, Any]:
        """The home and standby settings, each its first allowed value until changed (``HOME_SETTINGS``)."""
        with self._connect() as conn:
            row = conn.execute("SELECT value_json FROM system_config WHERE key = 'home_standby'").fetchone()
        try:
            stored = json.loads(row["value_json"]) if row else {}
        except (TypeError, ValueError):
            stored = {}
        stored = stored if isinstance(stored, dict) else {}
        values: dict[str, Any] = {
            key: stored[key] if stored.get(key) in allowed else allowed[0] for key, allowed in HOME_SETTINGS.items()
        }
        if "stand_in_start" not in stored and values["copy_every"] not in FRESH_COPIES:
            # Saved before standing in by itself existed, when daily copies were the default: standing in by
            # itself is the default now, and it needs fresh copies.
            values["copy_every"] = HOME_SETTINGS["copy_every"][0]
        snoozed = stored.get("hand_back_snoozed_until")
        values["hand_back_snoozed_until"] = snoozed if isinstance(snoozed, str) else ""
        return values

    def set_home_settings(self, actor: str, **changes: Any) -> dict[str, Any]:
        """Change some home and standby settings; ValueError names a key or value that isn't allowed."""
        if not actor:
            raise ValueError("actor is required")
        for key, value in changes.items():
            if key == "hand_back_snoozed_until":
                if not isinstance(value, str):
                    raise ValueError("hand_back_snoozed_until must be a time")
            elif key not in HOME_SETTINGS or value not in HOME_SETTINGS[key] or isinstance(value, bool):
                raise ValueError(f"{key} can't be {value!r}")
        values = self.home_settings() | changes
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO system_config (key, value_json, updated_at, updated_by)
                VALUES ('home_standby', ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json,
                    updated_at = excluded.updated_at, updated_by = excluded.updated_by
            """,
                (json.dumps(values), _now(), actor),
            )
        return values

    def home_epoch(self) -> dict[str, Any]:
        """Which machine serves the core and its generation; generation 0 before any is recorded."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM home_epoch WHERE id = 1").fetchone()
        return dict(row) if row else {"generation": 0, "machine_id": "", "since": "", "reason": ""}

    def set_home_epoch(self, machine_id: str, reason: str, generation: int | None = None) -> int:
        """Record that ``machine_id`` serves the core now: the next generation, or ``generation`` when given
        (a copied database is told the number the move chose). Returns the generation."""
        if reason not in HOME_REASONS or not machine_id:
            raise ValueError("a home generation needs a machine and a known reason")
        with self._connect() as conn:
            current = conn.execute("SELECT generation FROM home_epoch WHERE id = 1").fetchone()
            number = generation if generation is not None else (current["generation"] if current else 0) + 1
            conn.execute(
                """
                INSERT INTO home_epoch (id, generation, machine_id, since, reason) VALUES (1, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET generation = excluded.generation, machine_id = excluded.machine_id,
                    since = excluded.since, reason = excluded.reason
            """,
                (number, machine_id, _now(), reason),
            )
        return number

    def set_preferred_home(self, machine_id: str) -> None:
        """Make ``machine_id`` the usual home (the only one)."""
        with self._connect() as conn:
            if not conn.execute(
                "SELECT 1 FROM machines WHERE id = ? AND forgotten_at IS NULL", (machine_id,)
            ).fetchone():
                raise LookupError(f"There is no machine {machine_id!r}.")
            conn.execute("UPDATE machines SET preferred_home = (id = ?)", (machine_id,))

    def chat_app(self) -> str:
        """The household chat app the owner chose; empty means the default (ctl.chat.chat_ops)."""
        with self._connect() as conn:
            row = conn.execute("SELECT value_json FROM system_config WHERE key = 'chat_app'").fetchone()
        try:
            value = json.loads(row["value_json"]) if row else ""
        except (TypeError, ValueError):
            value = ""
        return value if isinstance(value, str) else ""

    def set_chat_app(self, app_id: str, actor: str) -> None:
        if not app_id or not actor:
            raise ValueError("a chat app and an actor are required")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO system_config (key, value_json, updated_at, updated_by)
                VALUES ('chat_app', ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json,
                    updated_at = excluded.updated_at, updated_by = excluded.updated_by
            """,
                (json.dumps(app_id), _now(), actor),
            )

    def vault_seeded(self) -> dict[str, Any]:
        """When the owner last saved Mu3Lab logins to Vaultwarden, if ever."""
        with self._connect() as conn:
            row = conn.execute("SELECT updated_at, updated_by FROM system_config WHERE key = 'vault_seeded'").fetchone()
        return {
            "seeded": bool(row),
            "seeded_at": row["updated_at"] if row else "",
            "seeded_by": row["updated_by"] if row else "",
        }

    def mark_vault_seeded(self, actor: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO system_config (key, value_json, updated_at, updated_by)
                VALUES ('vault_seeded', 'true', ?, ?)
                ON CONFLICT(key) DO UPDATE SET updated_at = excluded.updated_at, updated_by = excluded.updated_by
            """,
                (_now(), actor),
            )

    def calendar_connection(self, owner_uid: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM calendar_connections WHERE owner_uid = ?", (owner_uid,)).fetchone()
        if not row:
            return None
        result = dict(row)
        try:
            result["calendars"] = json.loads(result.pop("calendars_json"))
        except (TypeError, ValueError):
            result["calendars"] = []
        return result

    def set_calendar_connection(
        self,
        owner_uid: str,
        username_hint: str,
        calendars: list[dict[str, str]],
        selected_id: str,
        *,
        state: str = "connected",
        error: str = "",
        success: bool = False,
    ) -> dict[str, Any]:
        if not owner_uid or len(owner_uid) > 256 or not selected_id:
            raise ValueError("invalid calendar connection metadata")
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO calendar_connections
                (owner_uid, username_hint, selected_calendar_id, calendars_json,
                 state, last_error, last_success_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner_uid) DO UPDATE SET
                    username_hint = excluded.username_hint,
                    selected_calendar_id = excluded.selected_calendar_id,
                    calendars_json = excluded.calendars_json,
                    state = excluded.state,
                    last_error = excluded.last_error,
                    last_success_at = CASE WHEN excluded.last_success_at != ''
                        THEN excluded.last_success_at ELSE calendar_connections.last_success_at END,
                    updated_at = excluded.updated_at
            """,
                (
                    owner_uid,
                    username_hint,
                    selected_id,
                    json.dumps(calendars, sort_keys=True),
                    state,
                    error,
                    now if success else "",
                    now,
                ),
            )
        return self.calendar_connection(owner_uid) or {}

    def delete_calendar_connection(self, owner_uid: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM calendar_connections WHERE owner_uid = ?", (owner_uid,))

    def service_identity(self, service_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM service_identity_state WHERE service_id = ?", (service_id,)).fetchone()
        if not row:
            return None
        result = dict(row)
        result["owner_uid"] = owners.get(service_id, self.database).get("owner_uid", "")
        try:
            result["last_error"] = json.loads(result.pop("last_error_json"))
        except (TypeError, ValueError):
            result["last_error"] = {}
        return result

    def set_service_identity(
        self,
        service_id: str,
        mode: str,
        state: str,
        *,
        owner_uid: str = "",
        job_id: str = "",
        detail: str = "",
        error: dict[str, Any] | None = None,
        verified: bool = False,
    ) -> dict[str, Any]:
        job_guard.checkpoint()
        if not service_id or mode not in IDENTITY_MODES or state not in IDENTITY_STATES:
            raise ValueError("invalid service identity state")
        owners.remember(service_id, {"owner_uid": owner_uid}, self.database)
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO service_identity_state
                (service_id, mode, state, last_job_id, detail,
                 last_error_json, last_verified_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(service_id) DO UPDATE SET
                    mode = excluded.mode, state = excluded.state,
                    last_job_id = excluded.last_job_id, detail = excluded.detail,
                    last_error_json = excluded.last_error_json,
                    last_verified_at = CASE WHEN excluded.last_verified_at != ''
                        THEN excluded.last_verified_at ELSE service_identity_state.last_verified_at END,
                    updated_at = excluded.updated_at
            """,
                (
                    service_id,
                    mode,
                    state,
                    job_id,
                    detail,
                    json.dumps(error or {}, sort_keys=True),
                    now if verified else "",
                    now,
                ),
            )
        return self.service_identity(service_id) or {}

    def app_installation(self, service_id: str) -> dict[str, Any] | None:
        """``installation``, or, for a foundation service (Authentik), which the installer sets up
        and nobody installs or stops, a record that it is installed and running."""
        found = self.installation(service_id)
        if found is not None:
            return found
        from ctl.manifest.catalog import CatalogError, cached

        try:
            foundation = cached().get(service_id).manifest.tier == "foundation"
        except (CatalogError, KeyError):
            return None
        if not foundation:
            return None
        return {"service_id": service_id, "state": "running", "installed_at": "foundation"}

    def installation(self, service_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM service_installations WHERE service_id = ?", (service_id,)).fetchone()
        if not row:
            return None
        result = dict(row)
        for column in ("image_digests_json", "last_error_json"):
            key = column.removesuffix("_json")
            try:
                result[key] = json.loads(result.pop(column))
            except (TypeError, ValueError):
                result[key] = {}
        return result

    def running_apps(self) -> frozenset[str]:
        """Every installed app Mu3Lab last saw running (or running with a problem), in one read."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT service_id FROM service_installations WHERE state IN ('running', 'degraded')"
            ).fetchall()
        return frozenset(str(row[0]) for row in rows)

    def reset_service(self, service_id: str) -> None:
        """Forget a failed or uninstalled optional app without touching application data.

        Runtime containers/projects are cleaned by the service operation.  The
        control-plane projection is removed here so the next catalog refresh
        derives a fresh planned/not-installed state instead of preserving a
        stale failed or initialization record.
        """
        job_guard.checkpoint()
        if not service_id:
            return
        with self._connect() as conn:
            conn.execute("DELETE FROM service_installations WHERE service_id = ?", (service_id,))
            conn.execute("DELETE FROM service_initializations WHERE service_id = ?", (service_id,))
            conn.execute("DELETE FROM service_identity_state WHERE service_id = ?", (service_id,))

    def calendar_owner_uids(self) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT owner_uid FROM calendar_connections").fetchall()
        return [str(row[0]) for row in rows]

    def provider(self, provider_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM provider_connections WHERE provider_id = ?", (provider_id,)).fetchone()
        if not row:
            return None
        result = dict(row)
        result["enabled"] = bool(result["enabled"])
        for column, fallback in (("model_samples_json", []), ("last_error_json", {})):
            key = column.removesuffix("_json")
            try:
                result[key] = json.loads(result.pop(column))
            except (TypeError, ValueError):
                result[key] = fallback
        return result

    def providers(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT provider_id FROM provider_connections ORDER BY updated_at DESC").fetchall()
        return [item for row in rows if (item := self.provider(str(row["provider_id"]))) is not None]

    def set_provider(
        self,
        provider_id: str,
        label: str,
        *,
        enabled: bool = True,
        state: str = "saved",
        models: list[str] | None = None,
        error: dict[str, Any] | None = None,
        attempted: bool = False,
        verified: bool = False,
        job_id: str = "",
        replace_models: bool = False,
    ) -> dict[str, Any]:
        if not provider_id or state not in PROVIDER_STATES or not label:
            raise ValueError("invalid provider connection state")
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO provider_connections
                (provider_id, label, enabled, state, model_samples_json, last_attempt_at,
                 last_verified_at, last_error_json, active_job_id, config_revision, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(provider_id) DO UPDATE SET label = excluded.label,
                    enabled = excluded.enabled, state = excluded.state,
                    model_samples_json = CASE WHEN ? = 1
                        THEN excluded.model_samples_json
                        WHEN excluded.model_samples_json != '[]'
                        THEN excluded.model_samples_json ELSE provider_connections.model_samples_json END,
                    last_attempt_at = CASE WHEN excluded.last_attempt_at != ''
                        THEN excluded.last_attempt_at ELSE provider_connections.last_attempt_at END,
                    last_verified_at = CASE WHEN excluded.last_verified_at != ''
                        THEN excluded.last_verified_at ELSE provider_connections.last_verified_at END,
                    last_error_json = excluded.last_error_json,
                    active_job_id = excluded.active_job_id,
                    config_revision = provider_connections.config_revision + 1,
                    updated_at = excluded.updated_at
            """,
                (
                    provider_id,
                    label,
                    int(enabled),
                    state,
                    json.dumps(models or [], sort_keys=True),
                    now if attempted else "",
                    now if verified else "",
                    json.dumps(error or {}, sort_keys=True),
                    job_id,
                    now,
                    int(replace_models),
                ),
            )
        return self.provider(provider_id) or {}

    def delete_provider(self, provider_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM provider_connections WHERE provider_id = ?", (provider_id,))

    def set_installation(
        self,
        service_id: str,
        state: str,
        *,
        job_id: str = "",
        manifest_version: str = "",
        image_digests: dict[str, str] | None = None,
        route_state: str = "unknown",
        error: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        job_guard.checkpoint()
        if not service_id or state not in INSTALL_STATES:
            raise ValueError("invalid service installation state")
        now = _now()
        installed_at = now if state == "running" else ""
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT installed_at, config_revision FROM service_installations WHERE service_id = ?",
                (service_id,),
            ).fetchone()
            if existing and existing["installed_at"]:
                installed_at = existing["installed_at"]
            conn.execute(
                """
                INSERT INTO service_installations
                (service_id, state, manifest_version, image_digests_json, config_revision,
                 route_state, last_job_id, last_error_json, installed_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(service_id) DO UPDATE SET state = excluded.state,
                    manifest_version = CASE WHEN excluded.manifest_version != ''
                        THEN excluded.manifest_version ELSE service_installations.manifest_version END,
                    image_digests_json = CASE WHEN excluded.image_digests_json != '{}'
                        THEN excluded.image_digests_json ELSE service_installations.image_digests_json END,
                    route_state = excluded.route_state, last_job_id = excluded.last_job_id,
                    last_error_json = excluded.last_error_json,
                    installed_at = CASE WHEN service_installations.installed_at != ''
                        THEN service_installations.installed_at ELSE excluded.installed_at END,
                    updated_at = excluded.updated_at
            """,
                (
                    service_id,
                    state,
                    manifest_version,
                    json.dumps(image_digests or {}, sort_keys=True),
                    int(existing["config_revision"]) if existing else 0,
                    route_state,
                    job_id,
                    json.dumps(error or {}, sort_keys=True),
                    installed_at,
                    now,
                ),
            )
        return self.installation(service_id) or {}

    def initialization(self, service_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM service_initializations WHERE service_id = ?", (service_id,)).fetchone()
        if not row:
            return None
        result = dict(row)
        result["owner_uid"] = owners.get(service_id, self.database).get("owner_uid", "")
        try:
            result["last_error"] = json.loads(result.pop("last_error_json"))
        except (TypeError, ValueError):
            result["last_error"] = {}
        return result

    def set_initialization(
        self,
        service_id: str,
        mode: str,
        state: str,
        *,
        job_id: str = "",
        owner_uid: str = "",
        error: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        job_guard.checkpoint()
        if not service_id or state not in INITIALIZATION_STATES:
            raise ValueError("invalid service initialization state")
        owners.remember(service_id, {"owner_uid": owner_uid}, self.database)
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO service_initializations
                (service_id, mode, state, job_id,
                 last_error_json, verified_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(service_id) DO UPDATE SET mode = excluded.mode,
                    state = excluded.state, job_id = excluded.job_id,
                    last_error_json = excluded.last_error_json,
                    verified_at = CASE WHEN excluded.verified_at != '' THEN excluded.verified_at
                        ELSE service_initializations.verified_at END,
                    updated_at = excluded.updated_at
            """,
                (
                    service_id,
                    mode,
                    state,
                    job_id,
                    json.dumps(error or {}, sort_keys=True),
                    now if state == "ready" else "",
                    now,
                ),
            )
        return self.initialization(service_id) or {}

    def bump_config_revision(self, service_id: str, *, expected: int | None = None) -> int:
        """Count one configuration change; with ``expected``, only if nobody else changed it first."""
        job_guard.checkpoint()
        now = _now()
        with self._connect() as conn:
            if expected is not None:
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT config_revision FROM service_installations WHERE service_id = ?", (service_id,)
                ).fetchone()
                current = int(row[0]) if row else 0
                if current != expected:
                    raise RevisionConflict(current)
            conn.execute(
                """
                INSERT INTO service_installations (service_id, state, config_revision, updated_at)
                VALUES (?, 'config_required', 1, ?)
                ON CONFLICT(service_id) DO UPDATE SET
                    config_revision = service_installations.config_revision + 1,
                    updated_at = excluded.updated_at
            """,
                (service_id, now),
            )
            row = conn.execute(
                "SELECT config_revision FROM service_installations WHERE service_id = ?",
                (service_id,),
            ).fetchone()
        return int(row[0])

    def mcp_server(self, server_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM mcp_servers WHERE server_id = ?", (server_id,)).fetchone()
        if not row:
            return None
        result = dict(row)
        result["enabled"] = bool(result["enabled"])
        for column in ("tool_snapshot_json", "last_error_json"):
            key = column.removesuffix("_json")
            try:
                result[key] = json.loads(result.pop(column))
            except (TypeError, ValueError):
                result[key] = [] if key == "tool_snapshot" else {}
        return result

    def set_mcp_server(
        self,
        server_id: str,
        service_id: str,
        *,
        enabled: bool,
        state: str,
        tools: list[dict[str, Any]] | None = None,
        error: dict[str, Any] | None = None,
        verified: bool = False,
    ) -> dict[str, Any]:
        job_guard.checkpoint()
        if state not in MCP_STATES:
            raise ValueError("invalid MCP state")
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO mcp_servers
                (server_id, service_id, enabled, state, tool_snapshot_json,
                 last_verified_at, last_error_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(server_id) DO UPDATE SET enabled = excluded.enabled,
                    state = excluded.state, tool_snapshot_json = excluded.tool_snapshot_json,
                    last_verified_at = CASE WHEN excluded.last_verified_at != ''
                        THEN excluded.last_verified_at ELSE mcp_servers.last_verified_at END,
                    last_error_json = excluded.last_error_json, updated_at = excluded.updated_at
            """,
                (
                    server_id,
                    service_id,
                    int(enabled),
                    state,
                    json.dumps(tools or [], sort_keys=True),
                    now if verified else "",
                    json.dumps(error or {}, sort_keys=True),
                    now,
                ),
            )
        return self.mcp_server(server_id) or {}

    def machines(self, *, include_forgotten: bool = False) -> list[dict[str, Any]]:
        """Every machine Mu3Lab runs on, the home machine first, then by name.

        A machine that was removed or forgotten keeps its row (apps are recorded against it) but is not
        listed, unless ``include_forgotten`` asks for it.
        """
        where = "" if include_forgotten else "WHERE forgotten_at IS NULL "
        with self._connect() as conn:
            rows = conn.execute(f"SELECT * FROM machines {where}ORDER BY role != 'home', name").fetchall()
        return [dict(row) for row in rows]

    def machine(self, machine_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM machines WHERE id = ?", (machine_id,)).fetchone()
        return dict(row) if row else None

    def home_machine(self) -> dict[str, Any]:
        """The home machine's row.

        Raises LookupError until ``ensure_home_machine`` has run: every caller acts on a real
        machine, and an empty answer would quietly stand in for one.
        """
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM machines WHERE role = 'home'").fetchone()
        if not row:
            raise LookupError("Mu3Lab hasn't recorded its home machine yet.")
        return dict(row)

    def ensure_home_machine(self, name: str, slug: str) -> dict[str, Any]:
        """Add the home machine's row when there is none, and return the home machine.

        The API and the worker both call this at start-up, possibly at the same moment. The insert
        does nothing when a unique index already holds the row (one home, one id), so whichever
        comes first wins and the other reads its row.
        """
        if not name or not slug:
            raise ValueError("the home machine needs a name and an id")
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO machines (id, name, role, power, state, state_since, created_at, updated_at, preferred_home)
                VALUES (?, ?, 'home', 'always_on', 'on', ?, ?, ?, 1)
                ON CONFLICT DO NOTHING
            """,
                (slug, name, now, now, now),
            )
            home = conn.execute("SELECT id FROM machines WHERE role = 'home'").fetchone()
            conn.execute(
                "INSERT INTO home_epoch (id, generation, machine_id, since, reason) VALUES (1, 1, ?, ?, 'install') "
                "ON CONFLICT DO NOTHING",
                (home["id"], now),
            )
        return self.home_machine()

    def add_machine(self, machine_id: str, name: str, now: str, **fields: Any) -> dict[str, Any]:
        """Add a computer that is joining (a helper, state ``joining``) and return it.

        ``fields`` are the columns joining records (``node_id``, ``tailnet_ip``, ``lan_cidr``…),
        checked like ``set_machine``'s. A computer that is already part of Mu3Lab (same
        ``node_id``) or an id already used raises ValueError.
        """
        unknown = set(fields) - _MACHINE_FIELDS
        if unknown or not machine_id or not name:
            raise ValueError("a joining machine needs an id, a name and only known columns")
        columns = ["id", "name", "role", "state", "state_since", "created_at", "updated_at", *fields]
        values = [machine_id, name, "helper", "joining", now, now, now, *fields.values()]
        marks = ", ".join("?" for _ in columns)
        try:
            with self._connect() as conn:
                conn.execute(f"INSERT INTO machines ({', '.join(columns)}) VALUES ({marks})", values)
        except sqlite3.IntegrityError as exc:
            raise ValueError("That machine id or computer is already recorded.") from exc
        return self.machine(machine_id) or {}

    def set_machine(self, machine_id: str, **fields: Any) -> dict[str, Any]:
        """Change some of a machine's columns and return the machine.

        Field names become part of the SQL, so only names in ``_MACHINE_FIELDS`` are accepted;
        anything else is refused before it gets near the query.
        """
        unknown = set(fields) - _MACHINE_FIELDS
        if unknown:
            raise ValueError(f"a machine has no changeable {', '.join(sorted(unknown))}")
        for column, allowed in _MACHINE_CHOICES.items():
            if column in fields and fields[column] not in allowed:
                raise ValueError(f"a machine's {column} must be one of {', '.join(allowed)}")
        assignments = "".join(f"{column} = ?, " for column in fields)
        with self._connect() as conn:
            changed = conn.execute(
                f"UPDATE machines SET {assignments}updated_at = ? WHERE id = ?",
                (*fields.values(), _now(), machine_id),
            ).rowcount
        if not changed:
            raise LookupError(f"There is no machine {machine_id!r}.")
        return self.machine(machine_id) or {}

    def set_machine_state(self, machine_id: str, state: str, *, now: str) -> dict[str, Any]:
        """Record a machine's state and return the machine.

        ``state_since`` moves only when the state really changes, so seeing the same state again
        keeps "Asleep since 02:10" true.
        """
        if state not in MACHINE_STATES:
            raise ValueError(f"unknown machine state {state!r}")
        with self._connect() as conn:
            changed = conn.execute(
                """
                UPDATE machines SET state_since = CASE WHEN state = ? THEN state_since ELSE ? END,
                    state = ?, updated_at = ?
                WHERE id = ?
            """,
                (state, now, state, now, machine_id),
            ).rowcount
        if not changed:
            raise LookupError(f"There is no machine {machine_id!r}.")
        return self.machine(machine_id) or {}

    def swap_home_machine(self, old_id: str, new_id: str, old_fields: dict[str, Any], *, now: str) -> None:
        """Make ``new_id`` the home machine and ``old_id`` an ordinary machine that is on.

        One transaction, because exactly one machine is home at every moment (a unique index holds
        that). ``old_fields`` are what the old home's row must now say about it as another machine
        (its addresses, hardware report, SSH user): home's row never held them. ValueError when
        the machines aren't the home machine and another one.
        """
        unknown = set(old_fields) - _MACHINE_FIELDS
        if unknown:
            raise ValueError(f"a machine has no changeable {', '.join(sorted(unknown))}")
        assignments = "".join(f"{column} = ?, " for column in old_fields)
        with self._connect() as conn:
            roles = {row["id"]: row["role"] for row in conn.execute("SELECT id, role FROM machines")}
            if roles.get(old_id) != "home" or roles.get(new_id) != "helper":
                raise ValueError("Only another machine can take over from the home machine.")
            conn.execute(
                f"UPDATE machines SET {assignments}role = 'helper', state = 'on', state_since = ?, updated_at = ? "
                "WHERE id = ?",
                (*old_fields.values(), now, now, old_id),
            )
            conn.execute(
                # Its power habit stays: a home never sleeps anyway (power.should_sleep), and the habit
                # applies again once it isn't home (plan 16.6).
                "UPDATE machines SET role = 'home', state = 'on', keep_awake_until = NULL, updated_at = ? WHERE id = ?",
                (now, new_id),
            )

    def delete_machine(self, machine_id: str) -> None:
        """Forget a machine, its wake requests and which join code it used.

        The code keeps its "used" mark, so it can't be used again, but no longer names the machine:
        a later computer given the same id would otherwise show up as the one that used it.

        The home machine is never deleted (there is always exactly one), and the foreign key
        refuses while an app is still placed on the machine.
        """
        with self._connect() as conn:
            row = conn.execute("SELECT role FROM machines WHERE id = ?", (machine_id,)).fetchone()
            if row and row["role"] == "home":
                raise ValueError("The home machine can't be removed.")
            conn.execute("DELETE FROM machine_wake_requests WHERE machine_id = ?", (machine_id,))
            conn.execute("UPDATE machine_joins SET machine_id = NULL WHERE machine_id = ?", (machine_id,))
            conn.execute("DELETE FROM machines WHERE id = ?", (machine_id,))

    def forget_machine(self, machine_id: str, *, now: str) -> None:
        """Mark a machine as gone for good: it is no longer listed, and its apps are lost.

        The row stays (``app_machines`` points at it). Its Tailscale node id is cleared so the same
        computer can join again as a new machine, and its wake requests and join code mark go.
        """
        with self._connect() as conn:
            row = conn.execute("SELECT role FROM machines WHERE id = ?", (machine_id,)).fetchone()
            if row is None:
                raise LookupError(f"There is no machine {machine_id!r}.")
            if row["role"] == "home":
                raise ValueError("The home machine can't be removed.")
            conn.execute("DELETE FROM machine_wake_requests WHERE machine_id = ?", (machine_id,))
            conn.execute("UPDATE machine_joins SET machine_id = NULL WHERE machine_id = ?", (machine_id,))
            conn.execute(
                "UPDATE machines SET forgotten_at = ?, state = 'offline', state_since = ?, node_id = '', "
                "keep_awake_until = NULL, updated_at = ? WHERE id = ?",
                (now, now, now, machine_id),
            )

    def lost_apps(self) -> dict[str, str]:
        """Each app whose machine was removed or forgotten, with that machine's id."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT app_machines.app_id, app_machines.machine_id FROM app_machines "
                "JOIN machines ON machines.id = app_machines.machine_id WHERE machines.forgotten_at IS NOT NULL"
            ).fetchall()
        return {str(row["app_id"]): str(row["machine_id"]) for row in rows}

    def placed_on(self, app_id: str) -> dict[str, Any] | None:
        """The machine an app was placed on, or None when it has no placement and runs on home.

        One query, because the machine of every Docker Compose command comes from here.
        """
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT machines.* FROM app_machines JOIN machines ON machines.id = app_machines.machine_id
                WHERE app_machines.app_id = ?
            """,
                (app_id,),
            ).fetchone()
        return dict(row) if row else None

    def app_machine(self, app_id: str) -> str:
        """The id of the machine an app runs on: the home machine unless it was placed elsewhere."""
        return str((self.placed_on(app_id) or self.home_machine())["id"])

    def place_app(self, app_id: str, machine_id: str, old_copy: dict[str, Any] | None) -> None:
        """Record that an app now runs on ``machine_id``.

        ``old_copy`` describes the data a move left on the machine the app came from
        (``ctl.machines.old_copies`` deletes it later); None means there is none.
        """
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO app_machines (app_id, machine_id, since, old_copy_json) VALUES (?, ?, ?, ?)
                ON CONFLICT(app_id) DO UPDATE SET machine_id = excluded.machine_id,
                    since = excluded.since, old_copy_json = excluded.old_copy_json
            """,
                (app_id, machine_id, _now(), None if old_copy is None else json.dumps(old_copy, sort_keys=True)),
            )

    def unplace_app(self, app_id: str) -> None:
        """Forget where an app runs, so it counts as home's again (it was uninstalled, or its install failed)."""
        with self._connect() as conn:
            conn.execute("DELETE FROM app_machines WHERE app_id = ?", (app_id,))

    def old_copies(self) -> dict[str, dict[str, Any]]:
        """Each moved app's old copy still on its previous machine, by app id.

        Not tolerant of a garbled record on purpose: Mu3Lab writes these itself, and skipping one
        would hide data left on a disk.
        """
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT app_id, old_copy_json FROM app_machines WHERE old_copy_json IS NOT NULL"
            ).fetchall()
        return {str(row["app_id"]): json.loads(row["old_copy_json"]) for row in rows}

    def clear_old_copy(self, app_id: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE app_machines SET old_copy_json = NULL WHERE app_id = ?", (app_id,))

    def create_join(
        self, join_id: str, code_hash: str, created_by: str, *, now: str, expires_at: str
    ) -> dict[str, Any]:
        """Record a code that lets one computer join; only the code's hash is kept."""
        if not join_id or not code_hash or not created_by:
            raise ValueError("a join needs an id, a code hash and who created it")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO machine_joins (id, code_hash, created_by, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
            """,
                (join_id, code_hash, created_by, now, expires_at),
            )
        return self.join(join_id) or {}

    def use_join(self, code_hash: str, now: str) -> dict[str, Any] | None:
        """Mark the unused, unexpired join with this code used and return it; None otherwise.

        One UPDATE checks and marks together, so two computers sending the same code at once can't
        both get in. Times compare as text, so ``now`` must be written like ``_now()``.
        """
        with self._connect() as conn:
            rows = conn.execute(
                """
                UPDATE machine_joins SET used_at = ?
                WHERE code_hash = ? AND used_at IS NULL AND expires_at > ?
                RETURNING *
            """,
                (now, code_hash, now),
            ).fetchall()
        return dict(rows[0]) if rows else None

    def open_joins(self, now: str) -> list[dict[str, Any]]:
        """The codes that can still be used: not used, not cancelled, not expired."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM machine_joins WHERE used_at IS NULL AND expires_at > ?", (now,)
            ).fetchall()
        return [dict(row) for row in rows]

    def joins_used_since(self, since: str) -> list[dict[str, Any]]:
        """The codes used at or after ``since`` (written like ``_now()``)."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM machine_joins WHERE used_at >= ?", (since,)).fetchall()
        return [dict(row) for row in rows]

    def join(self, join_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM machine_joins WHERE id = ?", (join_id,)).fetchone()
        return dict(row) if row else None

    def cancel_join(self, join_id: str, now: str) -> bool:
        """End an unused code now (it then reads as expired); False when it was used or is gone."""
        with self._connect() as conn:
            return bool(
                conn.execute(
                    "UPDATE machine_joins SET expires_at = ? WHERE id = ? AND used_at IS NULL AND expires_at > ?",
                    (now, join_id, now),
                ).rowcount
            )

    def set_join_machine(self, join_id: str, machine_id: str) -> None:
        """Record which machine used a join code."""
        with self._connect() as conn:
            conn.execute("UPDATE machine_joins SET machine_id = ? WHERE id = ?", (machine_id, join_id))

    def ask_to_wake(self, machine_id: str, uid: str, app_id: str, now: str) -> bool:
        """Record a person asking the administrators to wake a machine; False when it isn't news.

        It isn't news when the same person asked in the last 15 minutes and nobody answered since,
        so tapping "Ask to wake" again doesn't alert the administrators again. One statement decides
        and records, so two taps at once count once. ``now`` is written like ``_now()``.
        """
        ask_again_from = (datetime.fromisoformat(now) - WAKE_ASK_AGAIN).isoformat(timespec="seconds")
        with self._connect() as conn:
            recorded = conn.execute(
                """
                INSERT INTO machine_wake_requests (machine_id, uid, app_id, asked_at) VALUES (?, ?, ?, ?)
                ON CONFLICT(machine_id, uid) DO UPDATE SET app_id = excluded.app_id,
                    asked_at = excluded.asked_at, answered_at = NULL
                WHERE machine_wake_requests.answered_at IS NOT NULL
                    OR machine_wake_requests.asked_at <= ?
            """,
                (machine_id, uid, app_id, now, ask_again_from),
            ).rowcount
        return recorded == 1

    def wake_requests(self, machine_id: str) -> list[dict[str, Any]]:
        """The requests to wake a machine nobody has answered yet, oldest first."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM machine_wake_requests
                WHERE machine_id = ? AND answered_at IS NULL ORDER BY asked_at
            """,
                (machine_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def answer_wake_requests(self, machine_id: str, now: str) -> None:
        """Mark every open request to wake a machine answered (it woke, or went back to sleep)."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE machine_wake_requests SET answered_at = ? WHERE machine_id = ? AND answered_at IS NULL",
                (now, machine_id),
            )

    def placements(self) -> dict[str, str]:
        """The machine id of every app placed on a machine, by app id; an app not listed runs on home.

        One query for a whole app list, where ``placed_on`` would ask once per app.
        """
        with self._connect() as conn:
            rows = conn.execute("SELECT app_id, machine_id FROM app_machines").fetchall()
        return {str(row["app_id"]): str(row["machine_id"]) for row in rows}
