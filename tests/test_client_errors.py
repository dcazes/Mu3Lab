"""A dashboard page that fails reports itself to the server log, a few times per person at most."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from ctl.api import create_app
from ctl.api.routes import system

MEMBER = {
    "x-mu3lab-proxy-token": "real-token",
    "x-authentik-username": "laura",
    "x-authentik-uid": "subject-laura",
    "x-authentik-email": "laura@example.test",
    "x-authentik-groups": "mu3lab-household",
    "host": "testserver",
    "origin": "https://testserver",
    "x-mu3lab-csrf": "bound",
}
REPORT = {"page": "/settings/ai", "message": "Cannot read properties of undefined", "stack": "at AiSettings"}


class ClientErrorTests(unittest.TestCase):
    def setUp(self):
        for target, value in (
            ("ctl.api.security.ingress_token", "real-token"),
            ("ctl.api.security.csrf_token", "bound"),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        system._client_errors.clear()
        self.client = TestClient(create_app())

    def test_a_failed_page_reaches_the_server_log_without_secrets(self):
        report = REPORT | {"message": "fetch failed: password=hunter2"}
        with self.assertLogs("mu3lab.dashboard", "WARNING") as logged:
            response = self.client.post("/api/v1/client-errors", headers=MEMBER, json=report)
        self.assertEqual(response.status_code, 200, response.text)
        line = "\n".join(logged.output)
        self.assertIn("/settings/ai", line)
        self.assertIn("laura", line)
        self.assertNotIn("hunter2", line)

    def test_a_page_failing_in_a_loop_logs_only_the_first_few(self):
        with self.assertLogs("mu3lab.dashboard", "WARNING") as logged:
            for _ in range(system.CLIENT_ERRORS_PER_PERSON + 5):
                self.assertEqual(
                    self.client.post("/api/v1/client-errors", headers=MEMBER, json=REPORT).status_code, 200
                )
        self.assertEqual(len(logged.output), system.CLIENT_ERRORS_PER_PERSON)

    def test_someone_outside_the_household_cannot_write_to_the_log(self):
        outsider = MEMBER | {"x-authentik-groups": "guests"}
        response = self.client.post("/api/v1/client-errors", headers=outsider, json=REPORT)
        self.assertEqual(response.status_code, 403)

    def test_oversized_reports_are_refused(self):
        response = self.client.post("/api/v1/client-errors", headers=MEMBER, json=REPORT | {"stack": "x" * 9000})
        self.assertEqual(response.status_code, 422)
