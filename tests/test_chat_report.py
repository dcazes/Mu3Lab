"""Why each installed app does or does not have an assistant in a person's chat."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from ctl.chat import chat_ops, librechat_ops
from ctl.store.control_state import ControlState


class ReportTests(unittest.TestCase):
    def test_the_report_shows_librechats_answer(self):
        def app(app_id):
            manifest = Mock(id=app_id)
            manifest.name = app_id.title()
            return Mock(id=app_id, manifest=manifest)

        apps = [app(name) for name in ("ready", "stopped", "broken", "down", "new", "asleep")]
        servers = {
            "ready-mcp": {"enabled": True, "state": "live"},
            "stopped-mcp": {"enabled": True, "state": "stopped"},
            "broken-mcp": {"enabled": True, "state": "live"},
            "down-mcp": {"enabled": True, "state": "degraded"},
            "new-mcp": {"enabled": True, "state": "live"},
        }
        state = Mock()
        state.installation.return_value = {"state": "running"}
        state.app_installation.return_value = {"state": "running"}
        state.mcp_server.side_effect = servers.get
        # "asleep" runs on another machine that sleeps: shown in chat as asleep, not as waiting to be added.
        servers["asleep-mcp"] = {"enabled": True, "state": "live"}
        state.machines.return_value = [{"id": "big", "name": "Big PC", "state": "asleep"}]
        state.placements.return_value = {"asleep": "big"}
        connectors = [
            Mock(id=name + "-mcp", service_id=name) for name in ("ready", "stopped", "broken", "down", "new", "asleep")
        ]
        record = {
            "checks": {
                "ready": {"status": "ready", "detail": "2 tools are switched on for it."},
                "stopped": {"status": "paused", "detail": "Switched off."},
                "broken": {"status": "failed", "detail": "LibreChat could not reach this app's tools."},
                "down": {"status": "paused", "detail": "Switched off."},
            },
            "account": "a1",
            "error": "",
        }
        with (
            patch.object(librechat_ops.ControlState, "runtime", return_value=state),
            patch.object(librechat_ops.records, "get", return_value=record),
            patch.object(librechat_ops, "load_connectors", return_value=connectors),
            patch.object(librechat_ops, "load_registry"),
            patch.object(librechat_ops, "cached", return_value=Mock(apps=apps)),
        ):
            report = {item["id"]: item for item in librechat_ops.assistant_report("me", operator=True)}
        self.assertEqual(
            {key: item["status"] for key, item in report.items()},
            {
                "ready": "ready",
                "stopped": "paused",
                "broken": "failed",
                "down": "connector_down",
                "new": "pending",
                "asleep": "paused",
            },
        )
        self.assertIn("Big PC wakes", report["asleep"]["detail"])
        self.assertIn("could not reach", report["broken"]["detail"])


class ChatAppTests(unittest.TestCase):
    def test_librechat_is_the_chat_app_even_after_another_was_chosen_and_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = ControlState(Path(tmp) / "state.db")
            state.set_installation("lobehub", "running")
            state.set_chat_app("lobehub", "owner")  # chosen before the catalog dropped it
            with patch("ctl.chat.chat_ops.ControlState.runtime", return_value=state):
                self.assertEqual(chat_ops.selected().id, "librechat")
                with self.assertRaises(chat_ops.ChatError):
                    chat_ops.choose("lobehub", "owner")


if __name__ == "__main__":
    unittest.main()
