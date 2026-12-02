"""Upkeep asks only what it needs: one household reading per pass, nothing of stopped chat apps or a
stopped ContextForge."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from ctl.chat import chat_ops, mcp_ops
from ctl.household import people

ADMIN = {
    "uid": "u1",
    "username": "laura",
    "name": "Laura",
    "email": "laura@example.test",
    "is_active": True,
    "groups_obj": [{"name": people.ADMIN_GROUP}],
}


class FakeState:
    """Installations by app id, as ``ControlState`` answers them."""

    def __init__(self, states: dict[str, str]):
        self.states = states

    def installation(self, app_id):
        state = self.states.get(app_id)
        return {"state": state} if state else None

    app_installation = installation


class HouseholdReadingTests(unittest.TestCase):
    def setUp(self):
        self.client = MagicMock()
        self.client.users.return_value = [ADMIN]
        stack = [
            patch("ctl.household.people.Authentik.runtime", return_value=self.client),
            patch("ctl.household.people.access.holds", return_value={}),
            patch("ctl.household.people.signals.household_changed_at", return_value=0.0),
        ]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)
        self.addCleanup(people.reuse_readings, False)

    def test_the_dashboard_process_reads_authentik_every_time(self):
        people.reuse_readings(False)
        people.chat_people()
        people.operator_subjects()
        self.assertEqual(self.client.users.call_count, 2)

    def test_the_worker_reuses_one_reading_for_a_pass(self):
        people.reuse_readings()
        for _ in range(20):
            people.chat_people()
            people.operator_subjects()
            people.list_people()
        self.assertEqual(self.client.users.call_count, 1)

    def test_a_change_through_mu3lab_is_read_again_at_once(self):
        people.reuse_readings()
        people.chat_people()
        with patch("ctl.household.people.signals.household_changed_at", return_value=9e12):
            people.chat_people()
        self.assertEqual(self.client.users.call_count, 2)

    def test_a_reading_is_reused_for_a_minute_only(self):
        people.reuse_readings()
        with patch("ctl.household.people.time.time", return_value=1000.0):
            people.chat_people()
        with patch("ctl.household.people.time.time", return_value=1000.0 + people.READING_FRESH + 1):
            people.chat_people()
        self.assertEqual(self.client.users.call_count, 2)

    def test_callers_cannot_change_the_shared_reading(self):
        people.reuse_readings()
        people._household_users()[0]["email"] = "changed@example.test"
        self.assertEqual(people._household_users()[0]["email"], "laura@example.test")


class StoppedChatAppTests(unittest.TestCase):
    def test_a_stopped_chat_app_is_left_alone_until_it_starts(self):
        apps = [SimpleNamespace(id="open-webui", manifest=SimpleNamespace(name="Open WebUI"))]
        running = MagicMock()
        running.sync_agents.return_value = (True, "ok")
        state = FakeState({"open-webui": "stopped"})
        with (
            patch("ctl.chat.chat_ops.ControlState.runtime", return_value=state),
            patch("ctl.chat.chat_ops.chat_apps", return_value=apps),
            patch("ctl.chat.chat_ops.selected", return_value=apps[0]),
            patch("ctl.chat.chat_ops.backend", return_value=running),
            patch("ctl.calendars.calendar_tools.sync"),
            patch("ctl.ai.voice_tools.sync"),
        ):
            ok, detail = chat_ops.sync_agents(lambda _line: None)
            running.sync_agents.assert_not_called()
            self.assertTrue(ok)
            self.assertIn("is stopped", detail)
            state.states["open-webui"] = "running"
            chat_ops.sync_agents(lambda _line: None)
            running.sync_agents.assert_called_once()


class StoppedContextForgeTests(unittest.TestCase):
    def run_upkeep(self, gateway_state: str):
        server = SimpleNamespace(id="mcp-x", service_id="immich", status="accepted", per_person=False)
        state = FakeState({"immich": "running", "contextforge": gateway_state})
        state.mcp_server = lambda _id: {"enabled": True, "state": "prepared"}
        with (
            patch("ctl.chat.mcp_ops.ControlState.runtime", return_value=state),
            patch("ctl.chat.chat_ops.ControlState.runtime", return_value=state),
            patch("ctl.chat.contextforge_ops.retire_old_gateway"),
            patch("ctl.chat.mcp_ops.load_registry", return_value=MagicMock()),
            patch("ctl.chat.mcp_ops.load_catalog", return_value=[server]),
            patch("ctl.catalog.platform_apps.by_capability", return_value=SimpleNamespace(id="contextforge")),
            patch("ctl.engine.service_state._healthy", return_value=(True, "")),
            patch("ctl.chat.mcp_ops.sync_application") as sync,
        ):
            mcp_ops.reconcile_lifecycle(MagicMock(), lambda _line: None)
        return sync

    def test_connectors_wait_while_contextforge_is_stopped(self):
        self.run_upkeep("stopped").assert_not_called()

    def test_connectors_are_linked_once_contextforge_runs(self):
        self.run_upkeep("running").assert_called_once()


if __name__ == "__main__":
    unittest.main()
