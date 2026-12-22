"""R07: deactivation denies at once and revokes every Mu3Lab credential until done."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from ctl.api import create_app
from ctl.host.runtime import RuntimePaths
from ctl.household import access
from tests.test_app_security import OPERATOR, PROXY_TOKEN


class ApiDenialTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        paths = RuntimePaths(Path(temporary.name))
        patcher = patch("ctl.household.access.RuntimePaths", return_value=paths)
        patcher.start()
        self.addCleanup(patcher.stop)
        for target, value in (
            ("ctl.api.security.ingress_token", PROXY_TOKEN),
            ("ctl.api.security.csrf_token", "bound-token"),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(create_app(), base_url="https://host.ts.net")

    def test_held_operator_session_cannot_administer(self):
        self.assertEqual(self.client.get("/api/v1/system/config", headers=OPERATOR).status_code, 200)
        access.record(OPERATOR["x-authentik-uid"], "owner", "deactivated", "admin")
        response = self.client.get("/api/v1/system/config", headers=OPERATOR)
        self.assertEqual(response.status_code, 403)
        me = self.client.get("/api/v1/identity", headers=OPERATOR)
        if me.status_code == 200:
            self.assertFalse(me.json()["writes_enabled"])

    def test_unreadable_access_store_fails_closed(self):
        access.record("someone", "someone", "demoted", "admin")
        with patch("ctl.household.access.db.connect", side_effect=__import__("sqlite3").OperationalError("locked")):
            self.assertEqual(access.hold("anyone")["kind"], "deactivated")


class RetryTests(unittest.TestCase):
    """What could not be revoked while an app was off is revoked as soon as an app starts."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.paths = RuntimePaths(Path(temporary.name))
        self.paths.state.mkdir(parents=True)
        self.log: list[str] = []
        self.answers = False

    def gateway(self, _subject, _username):
        if not self.answers:
            raise RuntimeError("ContextForge could not be reached.")

    def run_at(self, now: float) -> int:
        with patch.dict(access.HANDLERS, dict.fromkeys(access.HANDLERS, lambda *_: None) | {"gateway": self.gateway}):
            return access.run(self.log.append, now=lambda: now, paths=self.paths)

    def test_an_app_that_started_makes_waiting_revocations_due_again(self):
        access.record("uid-sam", "sam", "deactivated", "admin", self.paths)
        now = 0.0
        for _ in range(9):  # an evening with ContextForge off: the wait has grown to an hour
            self.assertEqual(self.run_at(now), 1)
            now += access.RETRY_MAX_SECONDS
        self.assertEqual(len(self.log), 1, "the same problem is logged once")
        self.answers = True
        soon = now - access.RETRY_MAX_SECONDS + 30
        self.assertEqual(self.run_at(soon), 1)  # not due yet
        self.assertEqual(access.after_apps_started(frozenset({"mealie"}), frozenset({"mealie"}), self.paths), 0)
        self.assertEqual(
            access.after_apps_started(frozenset({"mealie"}), frozenset({"mealie", "contextforge"}), self.paths), 1
        )
        self.assertEqual(self.run_at(soon), 0)


if __name__ == "__main__":
    unittest.main()
