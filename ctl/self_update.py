"""Update Mu3Lab itself from the dashboard.

The dashboard and worker run from a git checkout. Updating is what
``selecting a tagged release and running ./install.sh`` does, limited to the steps that need no
administrator password: Python packages, the dashboard build, the sign-in
gate, core images and a restart. The checks come from the installer itself,
run by the newly pulled code, so a release that needs more (a new system
package, say) is undone before anything changes, and the person is asked to
run ``./install.sh`` in a terminal instead.

Only a clean checkout that GitHub is ahead of updates this way: a copy with
its own commits or uncommitted edits is a developer's, updated by hand.

Contract between releases: the worker running the *old* code pulls, then runs
``python -m ctl.self_update plan|finish`` from the *new* checkout, which
prints one JSON object as its last line. Keep that interface stable.

Going back (R17): before anything changes, Mu3Lab copies its database. Once
the new release's install steps start, the worker cannot safely undo them
itself (the dashboard has the database open, and the worker is about to be
replaced), so ``ctl/update_guard.py`` does it. The guard runs as its own
systemd unit from a copy outside the checkout. After the restart it checks
that the new release answers; if the release fails to install or to start,
it puts back the previous code, packages, dashboard and, if the database was
upgraded, the database copy, and starts the previous release again.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from ctl.host import job_guard, privilege, process, toolchain
from ctl.host.runtime import RuntimePaths
from ctl.tasks.jobs import JobStore
from ctl.updates import platform_releases

if TYPE_CHECKING:
    from ctl.install.steps import Step

SERVICE_ID = "mu3lab"
ACTION = "self_update"
# Installer steps whose fixes need no administrator password.
UNATTENDED = frozenset({"dashboard_build", "dashboard_protection", "core_images"})
# Restarting the dashboard and worker happens last, after the job is recorded.
RESTART_STEP = "service"
FETCH_TTL_SECONDS = 600
# ``finish`` can rebuild the dashboard and download core images.
NEW_CODE_TIMEOUTS = {"plan": 600, "finish": 4 * 3600}
UNITS = ("mu3lab-ctl.service", "mu3lab-worker.service")
HEALTH_URL = "http://127.0.0.1:8787/api/health"
DATABASE_COPY = "pre-update.db"
GUARD_PLAN = "update-guard.json"
GUARD_COPY = "update-guard.py"

Log = Callable[[str], None]
_cache: dict[str, Any] = {}


def _git(root: Path, *args: str, timeout: int = 60) -> tuple[int, str]:
    try:
        proc = process.completed(["git", "-C", str(root), *args], timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    return proc.returncode, (proc.stdout if proc.returncode == 0 else proc.stderr).strip()


def _head(root: Path) -> dict[str, str]:
    rc, out = _git(root, "log", "-1", "--format=%h%x09%cs")
    commit, _, date = out.partition("\t") if rc == 0 else ("", "", "")
    return {"commit": commit, "date": date}


def status(root: Path, *, refresh: bool = False) -> dict[str, Any]:
    """What GitHub has that this copy doesn't, and whether the dashboard may apply it."""
    from ctl import __version__

    result: dict[str, Any] = {
        "version": __version__,
        **_head(root),
        "available": False,
        "behind": 0,
        "changes": [],
        "blocked_reason": "",
        "checked_at": 0,
        "dashboard_outdated": dashboard_outdated(root),
    }
    last = last_update()
    if last:
        result["last_update"] = last
    current_tag = platform_releases.exact_tag(root)
    if not current_tag:
        result["blocked_reason"] = (
            "This is a development checkout. Build and update it by hand; automatic updates require a versioned release."
        )
        return result
    rc, remote = _git(root, "remote", "get-url", "origin")
    if rc or not remote:
        result["blocked_reason"] = "This copy has no release remote. Update it from a terminal."
        return result
    _rc, edited = _git(root, "status", "--porcelain", "--untracked-files=no")
    if edited:
        result["blocked_reason"] = "This copy has edited files. Commit or undo them before updating."
        return result
    cached = _cache.get(str(root))
    now = time.time()
    if refresh or not cached or now - cached > FETCH_TTL_SECONDS:
        rc, _out = _git(root, "fetch", "--quiet", "--tags", "origin", timeout=60)
        if rc:
            result["blocked_reason"] = "Mu3Lab couldn't reach its release remote. Try again later."
            return result
        _cache[str(root)] = cached = now
    result["checked_at"] = int(cached)
    _rc, values = _git(root, "tag", "--list", "v*")
    versions = [
        (tuple(int(n) for n in match.groups()), tag)
        for tag in values.splitlines()
        if (match := platform_releases.TAG.fullmatch(tag))
    ]
    latest = max(versions)[1] if versions else current_tag
    result.update({"version": current_tag.removeprefix("v"), "current_release": current_tag, "latest_release": latest})
    if latest == current_tag:
        return result
    rc, _out = _git(root, "merge-base", "--is-ancestor", "HEAD", latest)
    if rc:
        result["blocked_reason"] = (
            "The next release does not follow this installed version. Review it before updating manually."
        )
        return result
    _rc, changes = _git(root, "log", "--no-merges", "--format=%s", "-n", "30", f"HEAD..{latest}")
    _rc, behind = _git(root, "rev-list", "--count", f"HEAD..{latest}")
    result.update({"available": True, "behind": int(behind), "changes": changes.splitlines()})
    return result


_PR_MERGE = re.compile(r"^Merge pull request #\d+ from [^/\s]+/(\S+)")
_BRANCH_MERGE = re.compile(r"^Merge (?:remote-tracking )?branch '(?:origin/)?([^']+)'")
_NAMED_MERGE = re.compile(r"^Merge (\S+/\S+?):\s*(.+)$")


_CONVENTIONAL = re.compile(r"^(\w+)(?:\(([^)]+)\))?!?:\s*")


def _sentence(text: str) -> str:
    """ "fix(chat): switch assistants off" -> "Switch assistants off"."""
    text = _CONVENTIONAL.sub("", text.strip())
    return text[:1].upper() + text[1:]


def _scopes_title(changes: list[str]) -> str:
    """A run of direct commits, named by the areas it touched most ("Changes to livekit and install")."""
    counts: dict[str, int] = {}
    for change in changes:
        if (match := _CONVENTIONAL.match(change)) and match.group(2):
            for scope in match.group(2).split(","):
                counts[scope.strip()] = counts.get(scope.strip(), 0) + 1
    top = sorted(counts, key=lambda scope: -counts[scope])[:3]
    if not top:
        return "Smaller changes"
    return "Changes to " + (top[0] if len(top) == 1 else f"{', '.join(top[:-1])} and {top[-1]}")


def _branch_title(branch: str) -> str:
    """ "feature/livekit-voice" -> "Livekit voice"."""
    words = branch.rsplit("/", 1)[-1].replace("-", " ").replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def _merge_name(subject: str, body: str) -> tuple[str, str]:
    """(title, branch) of a merge commit, from GitHub's, git's or a hand-written merge message."""
    if match := _PR_MERGE.match(subject):
        # GitHub puts the pull request's title on the body's first line.
        first = body.strip().splitlines()[0].strip() if body.strip() else ""
        return _sentence(first) if first else _branch_title(match.group(1)), match.group(1)
    if match := _BRANCH_MERGE.match(subject):
        return _branch_title(match.group(1)), match.group(1)
    if match := _NAMED_MERGE.match(subject):
        return _sentence(match.group(2)), match.group(1)
    return _sentence(subject.removeprefix("Merge ")), ""


def _developments(root: Path, since: list[str], *, limit: int = 12, per: int = 30) -> list[dict[str, Any]]:
    """The changes in a range, one group per development: each merged branch or pull request, and each
    run of commits made straight on the line (named after the current branch when it is the newest)."""
    # Not \x1e/\x1f: Python counts those as whitespace, and _git strips its output.
    sep, end = "\x01", "\x02"
    _rc, out = _git(
        root, "log", "--first-parent", f"--format=%H{sep}%P{sep}%cs{sep}%s{sep}%b{end}", "-n", "200", *since
    )
    _rc, current = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    groups: list[dict[str, Any]] = []
    run: dict[str, Any] | None = None
    for record in out.split(end):
        fields = record.strip("\n").split(sep)
        if len(fields) < 5 or not fields[0]:
            continue
        sha, parents, date, subject, body = fields[0], fields[1].split(), fields[2], fields[3], fields[4]
        if len(parents) > 1:
            run = None
            _rc, changes = _git(root, "log", "--no-merges", "--format=%s", "-n", str(per), f"{parents[0]}..{sha}")
            title, branch = _merge_name(subject, body)
            if not changes:
                continue
            if branch and groups and groups[-1]["branch"] == branch:
                # The same branch merged again: one development.
                groups[-1]["changes"] += changes.splitlines()[: per - len(groups[-1]["changes"])]
            else:
                groups.append({"title": title, "branch": branch, "date": date, "changes": changes.splitlines()})
        else:
            if run is None:
                newest = not groups and current not in ("", "HEAD")
                run = {
                    "title": _branch_title(current) if newest else "",
                    "branch": current if newest else "",
                    "date": date,
                    "changes": [],
                }
                groups.append(run)
            if len(run["changes"]) < per:
                run["changes"].append(subject)
        if len(groups) > limit:
            break
    for group in groups:
        group["title"] = group["title"] or _scopes_title(group["changes"])
    return groups[:limit]


def history(root: Path, releases: int = 5, per_release: int = 30) -> list[dict[str, Any]]:
    """What changed in each recent release up to this copy, newest first, also split by development.

    A development checkout with no release tags shows its latest changes as one entry.
    """
    _rc, values = _git(root, "tag", "--merged", "HEAD", "--list", "v*")
    tags = sorted(
        (
            (tuple(int(n) for n in match.groups()), tag)
            for tag in values.splitlines()
            if (match := platform_releases.TAG.fullmatch(tag))
        ),
        reverse=True,
    )[: releases + 1]
    if not tags:
        _rc, changes = _git(root, "log", "--no-merges", "--format=%s", "-n", str(per_release))
        if not changes:
            return []
        return [
            {"version": "", **_head(root), "changes": changes.splitlines(), "developments": _developments(root, [])}
        ]
    entries = []
    for index, (_version, tag) in enumerate(tags[:releases]):
        since = [f"{tags[index + 1][1]}..{tag}"] if index + 1 < len(tags) else [tag]
        _rc, changes = _git(root, "log", "--no-merges", "--format=%s", "-n", str(per_release), *since)
        _rc, date = _git(root, "log", "-1", "--format=%cs", tag)
        entries.append(
            {
                "version": tag.removeprefix("v"),
                "date": date,
                "changes": changes.splitlines(),
                "developments": _developments(root, since),
            }
        )
    return entries


def last_update(paths: RuntimePaths | None = None) -> dict[str, str] | None:
    """How the most recent update ended, as the guard recorded it."""
    from ctl.update_guard import RESULT

    try:
        value = json.loads(((paths or RuntimePaths()).state / RESULT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    keys = ("state", "at", "detail", "from", "to")
    return {key: str(value.get(key, "")) for key in keys} if isinstance(value, dict) else None


# --- Run by the newly pulled code -------------------------------------------------


def _context(root: Path, log: Log) -> dict[str, Any]:
    return {
        "root": root,
        "log_fn": lambda _step: log,
        "inputs": {},
        "wait_input": None,
        "stopped": lambda: False,
        "emit": lambda _event: None,
        "progress": lambda _step, update: log(str(update.get("activity") or "")) if update.get("activity") else None,
        "account": lambda: None,
    }


def _settled(meta: Step, check: dict) -> bool:
    from ctl.install import dispatch as install_dispatch

    return (
        check.get("status") == "ok"
        or install_dispatch.fix_for_state(meta["id"], str(check.get("state", ""))) == "skip"
        or check.get("state") in meta.get("verify_ok_states", ())
    )


def plan(root: Path, log: Log) -> dict[str, Any]:
    """Installer steps this update needs, and those only ./install.sh can do."""
    from ctl.install import steps as install_steps

    ctx = _context(root, log)
    unattended, terminal = [], []
    for meta in install_steps.STEPS:
        try:
            check = meta["check"](ctx)
        except Exception as exc:  # a check that cannot run here needs a person at the terminal
            check = {"status": "missing", "state": "check_failed", "detail": str(exc)}
        if _settled(meta, check):
            continue
        if meta["id"] in UNATTENDED or meta["id"] == RESTART_STEP:
            unattended.append(meta["id"])
        else:
            terminal.append(meta["label"])
    return {"ok": True, "unattended": unattended, "terminal": terminal}


def finish(root: Path, log: Log) -> dict[str, Any]:
    """Run the password-free installer steps, then prepare the restart."""
    from ctl.bootstrap import stamps
    from ctl.install import services as install_services
    from ctl.install import steps as install_steps

    # An older Bitwarden CLI cannot open accounts a newer Vaultwarden makes.
    rc, out = toolchain.ensure_bw(root)
    if rc:
        return {"ok": False, "error": f"The Bitwarden tool could not be updated: {out[-300:]}"}
    ctx = _context(root, log)
    for meta in install_steps.STEPS:
        if meta["id"] not in UNATTENDED:
            continue
        check = meta["check"](ctx)
        if _settled(meta, check):
            continue
        log(f"{meta['label']}…")
        result = meta["fix"](check, ctx)
        if not result.get("ok") or not _settled(meta, meta["check"](ctx)):
            return {"ok": False, "error": f"{meta['label']}: {result.get('error') or 'still not ready'}"}
    error = install_services.write_service_units(root, log)
    if error:
        return {"ok": False, "error": error}
    rc, out = privilege._exec(["systemctl", "--user", "daemon-reload"])
    if rc:
        return {"ok": False, "error": f"systemd could not reload Mu3Lab's services: {out}"}
    stamps.write(install_services._services_stamp(), stamps.control_plane_digest(root))
    return {"ok": True}


def main(argv: list[str]) -> int:
    root = Path(__file__).resolve().parents[1]

    def log(line: str) -> None:
        print(line, file=sys.stderr, flush=True)

    command = argv[0] if argv else ""
    if command not in {"plan", "finish"}:
        print(json.dumps({"ok": False, "error": "usage: python -m ctl.self_update plan|finish"}))
        return 2
    try:
        result = plan(root, log) if command == "plan" else finish(root, log)
    except Exception as exc:
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result))
    return 0 if result.get("ok") else 1


# --- Run by the worker, still on the old code ---------------------------------------


class _Failed(Exception):
    def __init__(self, stage: str, code: str, message: str) -> None:
        super().__init__(message)
        self.stage, self.code, self.message = stage, code, message


def _new_code(root: Path, command: str, log: Log) -> dict[str, Any]:
    """Run ``plan`` or ``finish`` from the checkout as it is now on disk."""
    argv = [str(root / ".venv" / "bin" / "python"), "-m", "ctl.self_update", command]

    def progress(line: str) -> None:
        if line.strip():
            log(line)

    # stderr carries progress, stdout the one-line JSON result; both drain at once.
    ran = process.run(argv, cwd=root, timeout=NEW_CODE_TIMEOUTS[command], on_line=progress, echo="stderr")
    if ran.status in {"not_found", "error"}:
        return {"ok": False, "error": ran.output}
    if ran.status == "timeout":
        return {"ok": False, "error": f"The new release's {command} step did not finish in time."}
    output = ran.stdout.splitlines()
    try:
        result = json.loads(output[-1]) if output else {}
    except ValueError:
        result = {}
    return result if isinstance(result, dict) and "ok" in result else {"ok": False, "error": "no result"}


def _python_packages(root: Path, log: Log) -> None:
    """The new code may need packages the old environment lacks; uv.lock is the truth."""
    log("Matching Python packages to the new release…")
    rc, out = toolchain.sync_python(root)
    if rc:
        raise _Failed("python_packages", "uv_sync_failed", f"Python packages could not be installed: {out[-300:]}")


def _run(argv: list[str], root: Path, timeout: int = 1800) -> tuple[int, str]:
    try:
        proc = process.completed(argv, cwd=root, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def _restore(root: Path, before: str, packages_changed: bool, log: Log) -> str:
    """Return the checkout (and, if already changed, its Python packages) to the running version.

    Returns guidance for the person when the previous packages could not be restored.
    """
    rc, out = _git(root, "checkout", "--quiet", "--detach", before, timeout=300)
    if rc:
        return (
            f" Mu3Lab could not return to the running version ({out[-200:]})."
            f" In a terminal, run: cd {root} && ./install.sh"
        )
    if not packages_changed:
        return ""
    try:
        _python_packages(root, log)
    except _Failed as failure:
        log(failure.message)
        return f" Its Python packages could not be restored. In a terminal, run: cd {root} && ./install.sh"
    return ""


def _copy_database(paths: RuntimePaths) -> Path:
    """A consistent copy of the control database while it is in use, to put back if the update fails."""
    from ctl.backup.platform_backup import _sqlite_copy

    target = paths.state / DATABASE_COPY
    target.unlink(missing_ok=True)
    _sqlite_copy(paths.state / "mu3lab.db", target)
    return target


def _start_guard(root: Path, mode: str, plan: dict[str, Any], log: Log, paths: RuntimePaths) -> bool:
    """Start the update guard as its own systemd unit, so it outlives the services it restarts."""
    guard = paths.state / GUARD_COPY
    shutil.copy2(Path(__file__).with_name("update_guard.py"), guard)
    plan_file = paths.state / GUARD_PLAN
    from ctl.store.secret_file import write_atomic

    write_atomic(plan_file, json.dumps(plan, indent=2).encode())
    interpreter = "/usr/bin/python3" if Path("/usr/bin/python3").is_file() else sys.executable
    unit = f"mu3lab-update-guard-{secrets.token_hex(4)}"
    rc, out = _run(
        ["systemd-run", "--user", "--collect", f"--unit={unit}", interpreter, str(guard), mode, str(plan_file)],
        root,
        timeout=60,
    )
    if rc:
        log(f"The update guard could not start ({out[-200:]}).")
        return False
    log(f"The update guard ({unit}) is {'checking the new release' if mode == 'verify' else 'going back'}.")
    return True


def _guard_plan(
    root: Path, before: str, current: dict[str, Any], job_id: str, paths: RuntimePaths, reason: str = ""
) -> dict[str, Any]:
    env = {key: value for key, value in os.environ.items() if key in {"PATH", "HOME", "LANG"}}
    env.update({key: value for key, value in toolchain.uv_environment(root).items() if key.startswith("UV_")})
    env["MU3LAB_RUNTIME_ROOT"] = str(paths.root)
    return {
        "root": str(root),
        "before": before,
        "running": current.get("current_release") or before[:8],
        "target": current["latest_release"],
        "job_id": job_id,
        "state": str(paths.state),
        "database": str(paths.state / "mu3lab.db"),
        "database_copy": str(paths.state / DATABASE_COPY),
        "units": list(UNITS),
        "health_url": HEALTH_URL,
        "env": env,
        "reason": reason,
        "old_worker_pid": os.getpid(),
    }


def _update(root: Path, step: Callable[[str, str], None], log: Log, job_id: str = "") -> str:
    current = status(root, refresh=True)
    if current["blocked_reason"]:
        raise _Failed("check", "update_blocked", current["blocked_reason"])
    if not current["available"]:
        return "Mu3Lab is already up to date."
    rc, before = _git(root, "rev-parse", "HEAD")
    if rc or not before:
        raise _Failed("check", "update_blocked", "Mu3Lab could not identify the running version.")
    paths = RuntimePaths()
    try:
        _copy_database(paths)
    except (OSError, ImportError) as exc:
        raise _Failed("check", "update_blocked", f"Mu3Lab could not copy its database before updating: {exc}") from exc
    except Exception as exc:  # sqlite3.Error: nothing has changed yet
        raise _Failed("check", "update_blocked", f"Mu3Lab could not copy its database before updating: {exc}") from exc
    step("download", f"Downloading {current['behind']} change(s) from GitHub.")
    rc, out = _git(root, "checkout", "--quiet", "--detach", current["latest_release"], timeout=300)
    if rc:
        raise _Failed("download", "pull_failed", f"The update could not be applied: {out[-300:]}")
    with job_guard.uncancellable():
        packages_changed = False
        try:
            try:
                platform_releases.assets(root, current["latest_release"])
            except (OSError, ValueError, httpx.HTTPError) as exc:
                raise _Failed("download", "release_verification_failed", str(exc)) from None
            # Until "finish" starts, any failure must leave the running version
            # exactly as it was: checkout and Python packages both.
            packages_changed = True
            _python_packages(root, log)
            step("plan", "Checking what this update needs.")
            needs = _new_code(root, "plan", log)
            terminal = list(needs.get("terminal") or []) if needs.get("ok") else ["the installer checks"]
            if terminal:
                raise _Failed(
                    "plan",
                    "needs_terminal",
                    "This update needs administrator access for: "
                    + ", ".join(terminal)
                    + ". Nothing changed. In a terminal, run: cd "
                    + str(root)
                    + f" && git checkout {current['latest_release']} && ./install.sh",
                )
        except _Failed as failure:
            failure.message += _restore(root, before, packages_changed, log)
            raise
        step("install", "Installing the update.")
        done = _new_code(root, "finish", log)
        if not done.get("ok"):
            error = str(done.get("error", "unknown error"))
            plan = _guard_plan(root, before, current, job_id, paths, reason=error[-300:])
            going_back = _start_guard(root, "rollback", plan, log, paths)
            raise _Failed(
                "install",
                "install_failed",
                f"Mu3Lab downloaded the update but couldn't finish it ({error}). "
                + (
                    f"It is going back to {plan['running']} by itself; the dashboard restarts in a few minutes."
                    if going_back
                    else f"Your apps keep running. In a terminal, run: cd {root} && ./install.sh"
                ),
            )
        if not _start_guard(root, "verify", _guard_plan(root, before, current, job_id, paths), log, paths):
            raise _Failed(
                "verify",
                "guard_failed",
                "The update was installed, but its recovery guard could not start. "
                "The automatic restart was withheld; administrator recovery is required.",
            )
    head = _head(root)
    return (
        f"Mu3Lab updated to {head['commit']} ({head['date']}). The dashboard restarts now; reload the page. "
        "Mu3Lab checks that it starts, and goes back to the previous version if it doesn't."
    )


def restart(log: Log) -> None:
    """Restart the dashboard and this worker; the worker stops after its current job."""
    rc, out = _run(["systemctl", "--user", "--no-block", "restart", *UNITS], Path.cwd(), timeout=30)
    if rc:
        log(f"Restart failed ({out}); run ./start.sh to restart Mu3Lab.")


# Held from the restart button's press until the restart, so a second press waits for the first.
restarting = threading.Lock()


def dashboard_outdated(root: Path) -> bool:
    """True when the dashboard's code changed since its page was last built (only a copy someone edits)."""
    from ctl.bootstrap import stamps

    return stamps.read(root / stamps.BUILD_STAMP) != stamps.dashboard_digest(root)


def rebuild_and_restart(root: Path, log: Log, failed: Callable[[str], None]) -> None:
    """Build the dashboard from its changed code, then restart, so the page matches the code it talks to.

    A failed build still restarts, on the page built before; ``failed`` hears why.
    """
    from ctl.updates import dashboard_build

    dist = root / "dashboard" / "dist"
    kept = root / "dashboard" / ".dist-before-restart"
    try:
        shutil.rmtree(kept, ignore_errors=True)
        if (dist / "index.html").is_file():
            shutil.copytree(dist, kept)
        try:
            ok, detail = dashboard_build.build(root, log)
        except OSError as exc:
            ok, detail = False, f"Dashboard build could not run: {exc}"
        if not ok:
            failed(detail)
            if kept.is_dir() and not (dist / "index.html").is_file():
                shutil.rmtree(dist, ignore_errors=True)
                shutil.copytree(kept, dist)
        shutil.rmtree(kept, ignore_errors=True)
        restart(log)
    finally:
        restarting.release()


def execute_claimed(store: JobStore, job: dict, worker_id: str, root: Path) -> None:
    job_id, actor = str(job["id"]), str(job.get("actor") or worker_id)

    def log(line: str) -> None:
        store.append_event(job_id, "log", line)

    def step(stage: str, detail: str) -> None:
        store.append_event(job_id, "stage", f"{stage}: {detail}")

    store.transition(job_id, "running", actor=actor, detail="Updating Mu3Lab.", step_id="check")
    try:
        detail = _update(root, step, log, job_id)
    except _Failed as failure:
        store.transition(
            job_id, "failed", actor=actor, detail=failure.message, error_code=failure.code, step_id=failure.stage
        )
        return
    store.transition(job_id, "succeeded", actor=actor, detail=detail, step_id="complete")
    if detail.startswith("Mu3Lab updated"):
        restart(log)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
