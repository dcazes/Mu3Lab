"""Mu3Lab itself: the dashboard's source and build, its settings file and the systemd services."""

from __future__ import annotations

import getpass
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from ctl.bootstrap import stamps
from ctl.host.runtime import RuntimePaths
from ctl.install import common
from ctl.tasks import actions
from ctl.updates import dashboard_build, platform_releases


def _src_check(root: Path) -> dict:
    """Dashboard source present? States: ready | missing (unfixable live —
    a missing source tree means a broken checkout, not a gap to fill)."""
    needed = [root / "dashboard" / "package.json", root / "dashboard" / "src" / "main.tsx"]
    absent = [str(path.relative_to(root)) for path in needed if not path.is_file()]
    if absent:
        return {
            "name": "dashboard_src",
            "status": "fail",
            "detail": f"Missing from checkout: {', '.join(absent)}.",
            "action": "Re-clone the repository (files, not setup).",
            "state": "missing",
            "blocking": True,
        }
    return {
        "name": "dashboard_src",
        "status": "ok",
        "detail": "Dashboard source present.",
        "action": "",
        "state": "ready",
        "blocking": False,
    }


def _build_check(root: Path) -> dict:
    """Built dashboard matches the current sources? States: stale | ready."""
    if not (root / "dashboard" / "dist" / "index.html").is_file():
        return common._row("dashboard_build", "missing", "The dashboard has not been built yet.", "stale")
    if stamps.read(root / stamps.BUILD_STAMP) != stamps.dashboard_digest(root):
        return common._row("dashboard_build", "missing", "The dashboard changed and will be rebuilt.", "stale")
    return common._row("dashboard_build", "ok", "The dashboard is built and up to date.", "ready")


def _env_check(root: Path) -> dict:
    """Root .env holds both MU3LAB_* tokens? States: ready | missing."""
    from ctl.store import env_secrets as _secrets

    values = _secrets.platform_values()
    absent = [key for key in _secrets.ROOT_ENV_KEYS if not values.get(key)]
    if absent:
        return {
            "name": "root_env",
            "status": "missing",
            "detail": f"Missing secret keys: {', '.join(absent)}.",
            "action": "step 3 generates them (existing keys kept).",
            "state": "missing",
            "blocking": False,
        }
    return {
        "name": "root_env",
        "status": "ok",
        "detail": "Secret keys present.",
        "action": "",
        "state": "ready",
        "blocking": False,
    }


def _user_service_active(unit: str) -> bool:
    """Return whether one user-level service is active, without raising."""
    try:
        return (
            subprocess.run(
                ["systemctl", "--user", "is-active", unit], capture_output=True, text=True, timeout=15
            ).returncode
            == 0
        )
    except OSError:
        return False


SERVICE_UNITS = ("mu3lab-ctl.service", "mu3lab-worker.service")
# The wake page is rendered with them but runs only while Mu3Lab is turned off (ctl/power.py).
WAKE_UNIT = "mu3lab-wake.service"
RENDERED_UNITS = (*SERVICE_UNITS, WAKE_UNIT)


def _unit_dir() -> Path:
    return Path.home() / ".config" / "systemd" / "user"


def _rendered_unit(root: Path, unit_name: str) -> str:
    template = root / "deploy" / unit_name
    rendered = template.read_text(encoding="utf-8").replace("@MU3LAB_ROOT@", str(root))
    return rendered.replace("@MU3LAB_STATE@", str(RuntimePaths().state))


def _services_stamp() -> Path:
    return RuntimePaths().runtime / stamps.SERVICES_STAMP_NAME


def _dashboard_healthy() -> bool:
    import urllib.request as _url

    try:
        with _url.urlopen("http://127.0.0.1:8787/api/health", timeout=5) as resp:
            return resp.status == 200
    except OSError:
        return False


def _service_check(root: Path) -> dict:
    """Dashboard and worker installed, current, and healthy?
    States: no_unit | outdated | inactive | unhealthy | ready."""
    unit_dir = _unit_dir()
    if any(not (unit_dir / unit).is_file() for unit in RENDERED_UNITS):
        return common._row(
            "service", "missing", "The dashboard and background worker are not installed yet.", "no_unit"
        )
    try:
        units_current = all(
            (unit_dir / unit).read_text(encoding="utf-8") == _rendered_unit(root, unit) for unit in RENDERED_UNITS
        )
    except OSError:
        units_current = False
    if not units_current or stamps.read(_services_stamp()) != stamps.control_plane_digest(root):
        return common._row(
            "service", "missing", "Mu3Lab was updated; the dashboard will restart on the new version.", "outdated"
        )
    if not _user_service_active("mu3lab-ctl.service"):
        return common._row("service", "missing", "The dashboard is stopped and will be started.", "inactive")
    if not _user_service_active("mu3lab-worker.service"):
        return common._row(
            "service", "missing", "The dashboard is running, but its background workflow worker is not.", "inactive"
        )
    if not _dashboard_healthy():
        return common._row("service", "missing", "The dashboard is running but not answering.", "unhealthy")
    return common._row("service", "ok", "The dashboard and background worker are running.", "ready")


def fix_dashboard_src(check: dict, ctx: dict) -> dict:
    # Unfixable by design: reached only when the checkout itself lacks files.
    return {"ok": False, "error": check.get("detail", "dashboard source missing")}


def fix_dashboard_build(check: dict, ctx: dict) -> dict:
    log = ctx["log_fn"]("dashboard_build")
    root = ctx["root"]
    tag = platform_releases.exact_tag(root)
    if tag:
        try:
            log(f"Downloading and verifying dashboard release {tag}.")
            platform_releases.install_dashboard(root, tag)
            return {"ok": True}
        except (OSError, ValueError, httpx.HTTPError) as exc:
            return {"ok": False, "error": f"The dashboard release could not be installed: {exc}"}
    ok, detail = dashboard_build.build(root, log)
    return {"ok": ok, "error": "" if ok else detail}


def fix_root_env(check: dict, ctx: dict) -> dict:
    from ctl.store import env_secrets as _secrets

    _values, added = _secrets.ensure_platform_tokens()
    log = ctx["log_fn"]("root_env")
    if added:
        log(f"generated keys (names only): {', '.join(added)} → encrypted secret store")
    else:
        log("all keys already present — touched nothing")
    return {"ok": True, "skipped": not added}


def _linger_enabled(user: str) -> bool:
    rc, out = actions.privilege._exec(["loginctl", "show-user", user, "--property=Linger"])
    return rc == 0 and out.strip() == "Linger=yes"


def write_unit(root: Path, unit_name: str, log: Callable[[str], None]) -> str:
    """Render one of this checkout's user units, if it changed. Returns an error, or ""."""
    if not (root / "deploy" / unit_name).is_file():
        return f"deploy/{unit_name} missing from checkout"
    unit_dir = _unit_dir()
    unit_dir.mkdir(parents=True, exist_ok=True)
    rendered = _rendered_unit(root, unit_name)
    unit_path = unit_dir / unit_name
    if not unit_path.is_file() or unit_path.read_text(encoding="utf-8") != rendered:
        unit_path.write_text(rendered, encoding="utf-8")
        log(f"wrote {unit_path}")
    return ""


def write_service_units(root: Path, log: Callable[[str], None]) -> str:
    """Render the dashboard, worker and wake-page units for this checkout. Returns an error, or ""."""
    for unit_name in RENDERED_UNITS:
        if error := write_unit(root, unit_name, log):
            return error
    return ""


def fix_service(check: dict, ctx: dict) -> dict:
    """Render units → keep running after logout → (re)start → verify health."""
    log = ctx["log_fn"]("service")
    root = ctx["root"]
    error = write_service_units(root, log)
    if error:
        return {"ok": False, "error": error}
    user = getpass.getuser()
    if not _linger_enabled(user):
        # Lets the dashboard keep running when the desktop user logs out.
        res = actions.privilege.run_privileged(["loginctl", "enable-linger", user], log)
        if res.get("need_terminal") or not res.get("ok"):
            return common._propagate(res)
    actions.privilege._exec(["systemctl", "--user", "daemon-reload"])
    log("$ systemctl --user daemon-reload")
    for unit_name in SERVICE_UNITS:
        rc, out = actions.privilege._exec(["systemctl", "--user", "enable", unit_name])
        log(f"$ systemctl --user enable {unit_name}")
        if rc == 0:
            rc, out = actions.privilege._exec(["systemctl", "--user", "restart", unit_name])
            log(f"$ systemctl --user restart {unit_name}")
        log(out or f"(exit {rc})")
        if rc != 0:
            return {"ok": False, "error": f"could not start {unit_name} (see log)"}
    for _attempt in range(30):
        if (
            _dashboard_healthy()
            and _user_service_active("mu3lab-ctl.service")
            and _user_service_active("mu3lab-worker.service")
        ):
            stamps.write(_services_stamp(), stamps.control_plane_digest(root))
            log("dashboard and workflow worker are running")
            return {"ok": True}
        time.sleep(2)
    if not _user_service_active("mu3lab-ctl.service"):
        return {"ok": False, "error": "dashboard service did not stay running"}
    if not _user_service_active("mu3lab-worker.service"):
        return {"ok": False, "error": "background workflow worker did not stay running"}
    return {"ok": False, "error": "dashboard service started but :8787 never answered"}
