"""Mu3Lab updates itself only from a clean GitHub copy, and undoes a pull it can't finish."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

from fastapi.testclient import TestClient

from ctl import self_update
from ctl.api import create_app
from ctl.host.runtime import RuntimePaths
from ctl.tasks.jobs import JobStore


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class _Checkout(unittest.TestCase):
    """An installed copy cloned from a remote, plus the maintainer's copy that pushes to it."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.remote = base / "remote.git"
        subprocess.run(["git", "init", "--quiet", "--bare", "-b", "main", str(self.remote)], check=True)
        self.maintainer = base / "maintainer"
        subprocess.run(
            ["git", "clone", "--quiet", str(self.remote), str(self.maintainer)], check=True, capture_output=True
        )
        self.commit("first")
        self.copy = base / "installed"
        subprocess.run(["git", "clone", "--quiet", str(self.remote), str(self.copy)], check=True, capture_output=True)
        self_update._cache.clear()

    def tearDown(self):
        self.temp.cleanup()

    def commit(self, message: str) -> None:
        (self.maintainer / "file.txt").write_text(message, encoding="utf-8")
        git(self.maintainer, "add", "file.txt")
        git(self.maintainer, "commit", "--quiet", "-m", message)
        tag = "v1.0." + git(self.maintainer, "rev-list", "--count", "HEAD")
        git(self.maintainer, "tag", tag)
        git(self.maintainer, "push", "--quiet", "--tags", "origin", "HEAD:main")

    def status(self) -> dict:
        return self_update.status(self.copy, refresh=True)


class StatusTests(_Checkout):
    def test_an_up_to_date_copy_has_nothing_to_offer(self):
        result = self.status()
        self.assertFalse(result["available"])
        self.assertEqual(result["blocked_reason"], "")

    def test_new_commits_on_github_are_offered_with_what_changed(self):
        self.commit("Approve Mealie v3.28.0")
        result = self.status()
        self.assertTrue(result["available"])
        self.assertEqual(result["changes"], ["Approve Mealie v3.28.0"])
        self.assertEqual(result["blocked_reason"], "")

    def test_preview_tags_and_untagged_changes_are_not_offered(self):
        (self.maintainer / "file.txt").write_text("preview")
        git(self.maintainer, "add", "file.txt")
        git(self.maintainer, "commit", "--quiet", "-m", "Preview UI")
        git(self.maintainer, "tag", "v9.0.0-rc.1")
        git(self.maintainer, "push", "--quiet", "--tags", "origin", "HEAD:main")
        self.assertFalse(self.status()["available"])

    def test_a_copy_with_its_own_commits_is_updated_by_hand(self):
        self.commit("upstream")
        (self.copy / "local.txt").write_text("x", encoding="utf-8")
        git(self.copy, "add", "local.txt")
        git(self.copy, "commit", "--quiet", "-m", "local")
        self.assertIn("development checkout", self.status()["blocked_reason"])

    def test_a_copy_with_edited_files_is_updated_by_hand(self):
        self.commit("upstream")
        (self.copy / "file.txt").write_text("edited", encoding="utf-8")
        self.assertIn("edited files", self.status()["blocked_reason"])

    def test_a_copy_without_a_github_branch_cannot_update_itself(self):
        git(self.copy, "remote", "remove", "origin")
        self.assertIn("no release remote", self.status()["blocked_reason"])


class HistoryTests(_Checkout):
    def test_each_release_lists_its_own_changes_newest_first(self):
        self.commit("Approve Mealie v3.28.0")
        git(self.copy, "pull", "--quiet", "--tags", "origin", "main")
        releases = self_update.history(self.copy)
        self.assertEqual([item["version"] for item in releases], ["1.0.2", "1.0.1"])
        self.assertEqual(releases[0]["changes"], ["Approve Mealie v3.28.0"])
        self.assertEqual(releases[1]["changes"], ["first"])

    def test_a_development_copy_shows_its_latest_changes(self):
        git(self.copy, "tag", "--delete", "v1.0.1")
        releases = self_update.history(self.copy)
        self.assertEqual(len(releases), 1)
        self.assertEqual(releases[0]["version"], "")
        self.assertEqual(releases[0]["changes"], ["first"])

    def test_changes_are_grouped_by_the_development_they_came_with(self):
        git(self.copy, "tag", "--delete", "v1.0.1")
        work = self.copy / "file.txt"

        def change(message: str) -> None:
            work.write_text(message, encoding="utf-8")
            git(self.copy, "commit", "--quiet", "-am", message)

        git(self.copy, "checkout", "--quiet", "-b", "fix/sign-in-sync")
        change("fix(rules): skip account sync while stopped")
        change("test(rules): stopped apps")
        git(self.copy, "checkout", "--quiet", "main")
        git(
            self.copy,
            "merge",
            "--quiet",
            "--no-ff",
            "fix/sign-in-sync",
            "-m",
            "Merge pull request #12 from dcazes/fix/sign-in-sync",
            "-m",
            "fix(rules): stopped-app account sync",
        )
        git(self.copy, "checkout", "--quiet", "-b", "feature/livekit-voice")
        change("feat(livekit): voice assistant app")
        developments = self_update.history(self.copy)[0]["developments"]
        # Newest first: the current branch's own commits, the merged pull request, then what came before.
        self.assertEqual(
            [(item["title"], item["branch"]) for item in developments],
            [
                ("Livekit voice", "feature/livekit-voice"),
                ("Stopped-app account sync", "fix/sign-in-sync"),
                ("Smaller changes", ""),
            ],
        )
        self.assertEqual(
            developments[1]["changes"], ["test(rules): stopped apps", "fix(rules): skip account sync while stopped"]
        )


class UpdateTests(_Checkout):
    def setUp(self):
        super().setUp()
        self.paths = RuntimePaths(Path(self.temp.name) / "runtime")
        self.paths.state.mkdir(parents=True)
        JobStore(self.paths.state / "mu3lab.db").jobs()  # creates the live control database
        self.guards: list[tuple[str, dict]] = []
        for target, value in (
            ("ctl.self_update.RuntimePaths", {"return_value": self.paths}),
            (
                "ctl.self_update._start_guard",
                {"side_effect": lambda _root, mode, plan, _log, _paths: self.guards.append((mode, plan)) or True},
            ),
        ):
            patcher = patch(target, **value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_update(self, plan: dict, finish: dict | None = None, packages=None):
        calls: list[str] = []
        self.package_syncs: list[str] = []

        def new_code(_root, command, _log):
            calls.append(command)
            return plan if command == "plan" else (finish or {"ok": True})

        def python_packages(root, _log):
            self.package_syncs.append(git(root, "rev-parse", "HEAD"))
            if packages:
                packages(len(self.package_syncs))

        store = JobStore(Path(self.temp.name) / "jobs.sqlite3")
        job = store.create(kind="update", service_id="mu3lab", action="self_update", actor="owner")
        with (
            patch.object(self_update, "_new_code", side_effect=new_code),
            patch.object(self_update, "_python_packages", side_effect=python_packages),
            patch("ctl.updates.platform_releases.assets"),
            patch.object(self_update, "restart") as restart,
        ):
            self_update.execute_claimed(store, store.get(job["id"]), "worker", self.copy)
        return store.get(job["id"]), calls, restart

    def test_declined_update_restores_the_running_versions_packages(self):
        before = git(self.copy, "rev-parse", "HEAD")
        self.commit("second")
        job, _calls, _restart = self.run_update({"ok": True, "unattended": [], "terminal": ["Docker"]})
        self.assertEqual(job["error_code"], "needs_terminal")
        # Synced once for the new release, then again for the restored version.
        self.assertEqual(len(self.package_syncs), 2)
        self.assertEqual(self.package_syncs[-1], before)

    def test_a_package_failure_returns_to_the_running_version(self):
        before = git(self.copy, "rev-parse", "HEAD")
        self.commit("second")

        def fail_first(attempt: int) -> None:
            if attempt == 1:
                raise self_update._Failed(
                    "python_packages", "uv_sync_failed", "Python packages could not be installed."
                )

        job, calls, restart = self.run_update({"ok": True, "unattended": [], "terminal": []}, packages=fail_first)
        self.assertEqual(job["error_code"], "uv_sync_failed")
        self.assertEqual(git(self.copy, "rev-parse", "HEAD"), before)
        self.assertEqual(self.package_syncs[-1], before)
        self.assertEqual(calls, [])
        restart.assert_not_called()

    def test_an_update_pulls_installs_then_restarts(self):
        self.commit("second")
        job, calls, restart = self.run_update({"ok": True, "unattended": ["service"], "terminal": []})
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual((self.copy / "file.txt").read_text(encoding="utf-8"), "second")
        self.assertEqual(calls, ["plan", "finish"])
        restart.assert_called_once()

    def test_an_update_needing_administrator_access_changes_nothing(self):
        before = git(self.copy, "rev-parse", "HEAD")
        self.commit("second")
        job, calls, restart = self.run_update({"ok": True, "unattended": [], "terminal": ["Docker"]})
        self.assertEqual(job["error_code"], "needs_terminal")
        self.assertIn("Docker", job["detail"])
        self.assertIn("./install.sh", job["detail"])
        self.assertEqual(git(self.copy, "rev-parse", "HEAD"), before)
        self.assertEqual(calls, ["plan"])
        restart.assert_not_called()

    def test_an_install_step_that_fails_goes_back_to_the_running_version_by_itself(self):
        before = git(self.copy, "rev-parse", "HEAD")
        self.commit("second")
        job, _calls, restart = self.run_update(
            {"ok": True, "unattended": [], "terminal": []}, {"ok": False, "error": "npm failed"}
        )
        self.assertEqual(job["error_code"], "install_failed")
        self.assertIn("npm failed", job["detail"])
        self.assertIn("going back", job["detail"])
        restart.assert_not_called()  # the guard stops, restores and starts the services itself
        mode, plan = self.guards[0]
        self.assertEqual((mode, plan["before"], plan["job_id"]), ("rollback", before, job["id"]))

    def test_the_database_is_copied_before_anything_changes(self):
        self.commit("second")
        job, _calls, _restart = self.run_update({"ok": True, "unattended": ["service"], "terminal": []})
        self.assertEqual(job["state"], "succeeded", job["detail"])
        copy = self.paths.state / self_update.DATABASE_COPY
        self.assertTrue(copy.is_file())
        self.assertEqual(oct(copy.stat().st_mode & 0o777), "0o600")

    def test_a_database_that_cannot_be_copied_stops_the_update_unchanged(self):
        before = git(self.copy, "rev-parse", "HEAD")
        self.commit("second")
        (self.paths.state / "mu3lab.db").unlink()
        job, calls, restart = self.run_update({"ok": True, "unattended": [], "terminal": []})
        self.assertEqual(job["error_code"], "update_blocked")
        self.assertEqual(git(self.copy, "rev-parse", "HEAD"), before)
        self.assertEqual(calls, [])
        restart.assert_not_called()

    def test_a_finished_update_is_checked_after_the_restart(self):
        self.commit("second")
        job, _calls, restart = self.run_update({"ok": True, "unattended": ["service"], "terminal": []})
        restart.assert_called_once()
        mode, plan = self.guards[0]
        self.assertEqual(mode, "verify")
        self.assertEqual(plan["target"], "v1.0.2")
        self.assertEqual(plan["units"], list(self_update.UNITS))
        self.assertEqual(plan["env"]["MU3LAB_RUNTIME_ROOT"], str(self.paths.root))
        self.assertIn("goes back", job["detail"])

    def test_failed_guard_launch_does_not_claim_success_or_restart(self):
        self.commit("second")
        with patch.object(self_update, "_start_guard", return_value=False):
            job, _calls, restart = self.run_update({"ok": True, "unattended": [], "terminal": []})
        self.assertEqual(job["state"], "failed")
        self.assertEqual(job["error_code"], "guard_failed")
        restart.assert_not_called()

    def test_nothing_to_do_when_already_up_to_date(self):
        job, calls, restart = self.run_update({"ok": True})
        self.assertEqual(job["state"], "succeeded")
        self.assertIn("already up to date", job["detail"])
        self.assertEqual(calls, [])
        restart.assert_not_called()


def _unlock() -> None:
    """Release the restart lock a test left held (the real restart ends the process instead)."""
    if self_update.restarting.locked():
        self_update.restarting.release()


class ApiTests(unittest.TestCase):
    headers: ClassVar[dict[str, str]] = {
        "x-mu3lab-proxy-token": "token",
        "x-authentik-username": "owner",
        "x-authentik-uid": "subject",
        "x-authentik-email": "owner@example.test",
        "x-authentik-groups": "mu3lab-operators",
        "host": "testserver",
        "origin": "https://testserver",
        "x-mu3lab-csrf": "bound",
    }

    def setUp(self):
        self.patches = [
            patch("ctl.api.security.ingress_token", return_value="token"),
            patch("ctl.api.security.csrf_token", return_value="bound"),
        ]
        for item in self.patches:
            item.start()
        self.client = TestClient(create_app())

    def tearDown(self):
        for item in self.patches:
            item.stop()

    def post(self, status: dict, active: list[dict]):
        with (
            patch.object(self_update, "status", return_value=status),
            patch("ctl.api.runtime.job_store") as store,
        ):
            store.return_value.by_idempotency_key.return_value = None
            store.return_value.active_jobs.return_value = active
            store.return_value.create.return_value = {"id": "j", "state": "queued"}
            response = self.client.post("/api/v1/system/update", headers=self.headers, json={})
        return response, store.return_value.create

    def test_the_update_is_queued_for_the_worker(self):
        response, create = self.post({"available": True, "blocked_reason": ""}, [])
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(create.call_args.kwargs["service_id"], "mu3lab")

    def test_running_tasks_must_finish_first(self):
        response, create = self.post({"available": True, "blocked_reason": ""}, [{"kind": "lifecycle"}])
        self.assertEqual(response.status_code, 409)
        create.assert_not_called()

    def test_a_copy_updated_by_hand_is_refused(self):
        response, create = self.post({"available": True, "blocked_reason": "This copy has edited files"}, [])
        self.assertEqual(response.status_code, 409)
        self.assertIn("edited files", response.text)
        create.assert_not_called()

    def restart(self, outdated: bool):
        """Press Restart Mu3Lab; returns the answer and what ran after it was sent."""
        with (
            patch("ctl.api.runtime.job_store") as store,
            patch.object(self_update, "dashboard_outdated", return_value=outdated),
            patch.object(self_update, "restart") as restart,
            patch.object(self_update, "rebuild_and_restart") as rebuild,
        ):
            store.return_value.active_jobs.return_value = []
            response = self.client.post("/api/v1/system/restart", headers=self.headers, json={})
        _unlock()
        return response, restart, rebuild

    def test_a_restart_with_no_dashboard_change_only_restarts(self):
        response, restart, rebuild = self.restart(outdated=False)
        self.assertEqual(response.status_code, 200, response.text)
        restart.assert_called_once()
        rebuild.assert_not_called()

    def test_a_restart_after_the_dashboards_code_changed_rebuilds_its_page_first(self):
        response, restart, rebuild = self.restart(outdated=True)
        self.assertIn("Rebuilding the dashboard", response.json()["message"])
        rebuild.assert_called_once()
        restart.assert_not_called()


class RebuildTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dist = self.root / "dashboard/dist"
        self.dist.mkdir(parents=True)
        (self.dist / "index.html").write_text("earlier page")
        self.assertTrue(self_update.restarting.acquire(blocking=False))
        self.addCleanup(_unlock)

    def rebuild(self, build):
        failures: list[str] = []
        with (
            patch("ctl.updates.dashboard_build.build", side_effect=build),
            patch.object(self_update, "restart") as restart,
        ):
            self_update.rebuild_and_restart(self.root, lambda _line: None, failures.append)
        self.assertFalse(self_update.restarting.locked())
        restart.assert_called_once()
        return failures

    def test_a_build_restarts_on_the_new_page(self):
        def build(root, _log):
            (root / "dashboard/dist/index.html").write_text("new page")
            return True, "Dashboard built."

        self.assertEqual(self.rebuild(build), [])
        self.assertEqual((self.dist / "index.html").read_text(), "new page")
        self.assertFalse((self.root / "dashboard/.dist-before-restart").exists())

    def test_a_failed_build_still_restarts_on_the_earlier_page_and_says_why(self):
        def build(root, _log):
            for item in (root / "dashboard/dist").iterdir():
                item.unlink()
            return False, "Dashboard build failed."

        self.assertEqual(self.rebuild(build), ["Dashboard build failed."])
        self.assertEqual((self.dist / "index.html").read_text(), "earlier page")

    def test_the_page_is_outdated_until_it_is_built_from_the_current_code(self):
        from ctl.bootstrap import stamps

        (self.root / "dashboard/src").mkdir()
        (self.root / "dashboard/src/main.tsx").write_text("one")
        self.assertTrue(self_update.dashboard_outdated(self.root))
        stamps.write(self.root / stamps.BUILD_STAMP, stamps.dashboard_digest(self.root))
        self.assertFalse(self_update.dashboard_outdated(self.root))
        (self.root / "dashboard/src/main.tsx").write_text("two")
        self.assertTrue(self_update.dashboard_outdated(self.root))


if __name__ == "__main__":
    unittest.main()
