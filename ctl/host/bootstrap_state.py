"""Small persistent record of human-completed bootstrap setup steps.

Only boolean acknowledgements and timestamps are stored. Passwords, URLs with
credentials, and application data never enter this file.
"""

from __future__ import annotations

import time

from ctl.host.runtime import RuntimePaths
from ctl.store import records
from ctl.store.secret_file import locked


def read(paths: RuntimePaths = RuntimePaths()) -> dict[str, object]:
    return records.get("bootstrap", "steps", paths)


def is_complete(step: str, paths: RuntimePaths = RuntimePaths(), inputs: dict | None = None) -> bool:
    return bool((inputs or {}).get(f"{step}_confirmed") or read(paths).get(step))


def confirm(step: str, paths: RuntimePaths = RuntimePaths()) -> None:
    with locked(paths.state / "bootstrap.lock"):
        values = read(paths)
        values[step] = {"confirmed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        records.put("bootstrap", "steps", values, paths)


def confirm_dashboard_ready(paths: RuntimePaths = RuntimePaths()) -> None:
    """Record only a validated operator snapshot, after its transaction closes."""
    records.put("bootstrap", "dashboard_ready", {"verified_at": time.time()}, paths)


def dashboard_ready_since(started: float, paths: RuntimePaths = RuntimePaths()) -> bool:
    verified = records.get("bootstrap", "dashboard_ready", paths).get("verified_at")
    return isinstance(verified, (int, float)) and verified >= started
