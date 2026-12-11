"""Restoring from backups during install (./install.sh --restore)."""

from __future__ import annotations

from ctl.host.runtime import RuntimePaths
from ctl.install import common


def _restore_check(ctx: dict) -> dict:
    from ctl.backup import rebuild

    if rebuild.status(RuntimePaths()).get("restored_at"):
        return {"status": "ok", "state": "ready", "detail": "Restored from your backups."}
    if not ctx.get("restore") and rebuild.interrupted(RuntimePaths()):
        # Never carry on with half the old data: only --restore may finish or redo it.
        return {"status": "missing", "state": "interrupted", "detail": "A rebuild from backups did not finish."}
    if not ctx.get("restore"):
        return {"status": "ok", "state": "not_requested", "detail": "Not restoring from backups."}
    return {"status": "missing", "state": "missing", "detail": "Mu3Lab will be restored from your backups."}


def fix_restore_backup(check: dict, ctx: dict) -> dict:
    from ctl.backup import rebuild

    if check.get("state") == "interrupted":
        return {
            "ok": False,
            "error": "A rebuild from your backups stopped before it finished. Run ./install.sh --restore "
            "again: it removes what it had restored and starts over.",
        }
    request = ctx["restore"]
    log = ctx["log_fn"]("restore_backup")
    common._update_progress(
        ctx,
        "restore_backup",
        phase="restoring",
        activity="Opening your backups and restoring Mu3Lab, sign-in, the vault and your apps.",
        timeout_seconds=6 * 3600,
    )
    try:
        result = rebuild.restore(request["source"], request["password"], log)
    except (rebuild.RebuildError, OSError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        request["password"] = ""  # needed only for this step; the restored settings hold it from here
    return {"ok": True, "detail": f"Restored Mu3Lab and {len(result['apps'])} apps from your backups."}
