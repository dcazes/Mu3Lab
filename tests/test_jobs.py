"""Control-plane job records are durable and never retain simple secret assignments."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ctl.tasks.jobs import JobStore, redact


class JobStoreTests(unittest.TestCase):
    def test_redaction_removes_common_secret_assignments(self):
        value = redact(
            "API_KEY=abc123 password: hunter2 person@example.com /home/person/private.log host.ts.net plain text"
        )
        self.assertNotIn("abc123", value)
        self.assertNotIn("hunter2", value)
        self.assertIn("[redacted]", value)
        self.assertNotIn("person@example.com", value)
        self.assertNotIn("/home/person", value)
        self.assertNotIn("host.ts.net", value)

    def test_job_and_audit_are_persisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "runtime" / "mu3lab.db")
            job = store.create(
                kind="backup",
                service_id="vaultwarden",
                action="snapshot",
                actor="operator",
                detail="token=not-for-storage",
            )
            store.transition(
                job["id"], "waiting_for_confirmation", actor="operator", detail="restore password: also-not-for-storage"
            )
            jobs = store.jobs()
            events = store.audit()
        self.assertEqual(jobs[0]["state"], "waiting_for_confirmation")
        self.assertNotIn("not-for-storage", jobs[0]["detail"])
        self.assertEqual(len(events), 2)

    def test_invalid_job_kind_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "db.sqlite3")
            with self.assertRaises(ValueError):
                store.create(kind="shell", service_id="x", action="rm", actor="operator")

    def test_idempotency_key_returns_the_original_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "db.sqlite3")
            first = store.create(
                kind="lifecycle",
                service_id="core-suite",
                action="install",
                actor="operator",
                idempotency_key="same-request",
            )
            second = store.create(
                kind="lifecycle",
                service_id="core-suite",
                action="install",
                actor="operator",
                idempotency_key="same-request",
            )
        self.assertEqual(first["id"], second["id"])

    def test_worker_reclaims_an_expired_lease_and_records_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            database = Path(tmp) / "db.sqlite3"
            store = JobStore(database)
            job = store.create(kind="lifecycle", service_id="core-suite", action="install", actor="operator")
            claimed = store.claim("worker-one")
            self.assertEqual(claimed["id"], job["id"])
            with sqlite3.connect(database) as conn:
                conn.execute(
                    "UPDATE jobs SET lease_expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (job["id"],)
                )
            reclaimed = store.claim("worker-two")
            self.assertEqual(reclaimed["lease_owner"], "worker-two")
            store.append_event(job["id"], "step.started", "password=never-store-this")
            self.assertNotIn("never-store-this", store.events(job["id"])[0]["detail"])

    def test_background_heartbeat_does_not_clear_current_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "db.sqlite3")
            job = store.create(kind="lifecycle", service_id="core-suite", action="install", actor="operator")
            store.claim("worker")
            self.assertTrue(store.heartbeat(job["id"], "worker", step_id="librechat"))
            self.assertTrue(store.heartbeat(job["id"], "worker"))
            current = next(item for item in store.jobs() if item["id"] == job["id"])
            self.assertEqual(current["step_id"], "librechat")

    def test_event_window_keeps_the_most_recent_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "db.sqlite3")
            job = store.create(kind="lifecycle", service_id="core-suite", action="install", actor="operator")
            for index in range(5):
                store.append_event(job["id"], "log", f"line {index}")
            events = store.events(job["id"], limit=2)
            self.assertEqual([event["detail"] for event in events], ["line 3", "line 4"])

    def test_terminal_jobs_cannot_return_to_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "db.sqlite3")
            job = store.create(kind="backup", service_id="vaultwarden", action="snapshot", actor="operator")
            store.transition(job["id"], "failed", actor="worker", detail="safe failure")
            with self.assertRaises(ValueError):
                store.transition(job["id"], "running", actor="worker")

    def test_only_one_active_operation_exists_per_resource(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "db.sqlite3")
            first = store.create(kind="lifecycle", service_id="core-suite", action="install", actor="operator")
            second = store.create(kind="lifecycle", service_id="core-suite", action="install", actor="operator")
        self.assertEqual(first["id"], second["id"])

    def test_failed_job_can_be_retried_as_a_new_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "db.sqlite3")
            first = store.create(kind="lifecycle", service_id="core-suite", action="install", actor="operator")
            store.transition(first["id"], "failed", actor="worker")
            retried = store.retry(first["id"], actor="operator", idempotency_key="retry-one")
        self.assertNotEqual(first["id"], retried["id"])
        self.assertEqual(retried["state"], "queued")

    def test_only_a_paused_move_resumes_from_cancelled(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "db.sqlite3")
            move = store.create(
                kind="lifecycle", service_id="system:machines", action="move-app", actor="o", params={"app": "x"}
            )
            other = store.create(kind="lifecycle", service_id="x", action="install", actor="o")
            for job in (move, other):
                store.transition(job["id"], "cancelled", actor="o")
            resumed = store.retry(move["id"], actor="o")
            self.assertEqual(resumed["state"], "queued")
            with self.assertRaises(ValueError):
                store.retry(other["id"], actor="o")


class JobHistoryTests(unittest.TestCase):
    def _store_with_old_job(self, tmp: str, state: str = "succeeded") -> tuple[JobStore, str]:
        store = JobStore(Path(tmp) / "runtime" / "mu3lab.db")
        old = store.create(kind="lifecycle", service_id="immich", action="install", actor="owner", detail="old")
        with sqlite3.connect(store.database) as conn:
            conn.execute(
                "UPDATE jobs SET created_at = '2020-01-01T00:00:00+00:00', state = ? WHERE id = ?", (state, old["id"])
            )
        for index in range(105):
            store.create(kind="lifecycle", service_id=f"app-{index}", action="install", actor="owner", detail="new")
        return store, str(old["id"])

    def test_a_job_stays_reachable_after_100_newer_jobs(self):
        from ctl.api.routes.jobs import _recent_job

        with tempfile.TemporaryDirectory() as tmp:
            store, old_id = self._store_with_old_job(tmp)
            self.assertNotIn(old_id, [job["id"] for job in store.jobs(limit=100)])
            self.assertEqual(_recent_job(store, old_id)["id"], old_id)

    def test_an_old_active_job_is_never_missed(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, old_id = self._store_with_old_job(tmp, state="running")
            self.assertIn(old_id, [job["id"] for job in store.active_jobs()])

    def test_reads_do_not_leave_connections_open(self):
        import gc
        import os

        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "runtime" / "mu3lab.db")
            store.create(kind="lifecycle", service_id="immich", action="install", actor="owner", detail="x")
            gc.disable()
            try:
                before = len(os.listdir("/proc/self/fd"))
                for _ in range(100):
                    store.jobs()
                after = len(os.listdir("/proc/self/fd"))
            finally:
                gc.enable()
        self.assertLess(after - before, 5)


class RetryIdentityTests(unittest.TestCase):
    def test_retry_saves_the_retrying_persons_identity_before_queueing(self):
        from unittest.mock import patch

        from ctl.api import runtime

        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "runtime" / "mu3lab.db")
            failed = store.create(kind="lifecycle", service_id="nextcloud", action="install", actor="owner")
            store.transition(failed["id"], "running", actor="worker")
            store.transition(failed["id"], "failed", actor="worker", detail="boom")
            saved: list[tuple[str, str, bool]] = []

            def record(job_id: str, **identity) -> None:
                saved.append((job_id, identity["owner_uid"], store.get(job_id) is None))

            operator = {"subject_id": "uid-1", "email": "o@example.test", "username": "owner", "name": "Owner"}
            with patch("ctl.api.runtime.workflow_secrets.save_job_identity", side_effect=record):
                retried = store.retry(failed["id"], actor="owner", prepare=runtime.identity_for_job(operator))
        # Saved for the new job, under the retrying person, before the job existed.
        self.assertEqual(saved, [(retried["id"], "uid-1", True)])

    def test_failed_identity_save_creates_no_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "runtime" / "mu3lab.db")

            def broken(_job_id: str) -> None:
                raise RuntimeError("storage unavailable")

            with self.assertRaises(RuntimeError):
                store.create(kind="lifecycle", service_id="immich", action="install", actor="o", prepare=broken)
            self.assertEqual(store.jobs(), [])
