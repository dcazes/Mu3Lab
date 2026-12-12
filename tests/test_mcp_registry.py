"""MCP registry exposes application-data tools without infrastructure control."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ctl.catalog.registry import load
from ctl.chat.mcp_catalog import load as load_mcp_catalog
from ctl.chat.mcp_registry import snapshot
from ctl.store.control_state import ControlState

INFRASTRUCTURE = {"vaultwarden", "ingress", "ollama", "litellm", "freellmapi", "librechat"}
# Platform services whose connector only reads, for administrators only (catalog-enforced).
READ_ONLY_INFRASTRUCTURE = {"authentik", "kopia-ui"}


class McpRegistryTests(unittest.TestCase):
    def _snapshot(self, installed: dict[str, str], env: dict[str, str] | None = None) -> dict:
        registry = load()
        with tempfile.TemporaryDirectory() as tmp:
            state = ControlState(Path(tmp) / "control.sqlite3")
            for service_id, service_state in installed.items():
                state.set_installation(service_id, service_state)
            with (
                patch("ctl.chat.mcp_registry.ControlState.runtime", return_value=state),
                patch("ctl.chat.mcp_registry.read_runtime_env", return_value=env or {}),
            ):
                return snapshot(registry, installed)

    def test_tools_are_only_what_discovery_reported(self):
        result = self._snapshot({"mealie": "running", "actual-budget": "running"})
        servers = {server["id"]: server for server in result["servers"]}
        self.assertEqual(servers["mealie-community"]["tools"], [])

    def test_infrastructure_services_never_have_an_mcp_server(self):
        exposed = {server.service_id for server in load_mcp_catalog(load())}
        self.assertFalse(exposed & INFRASTRUCTURE)

    def test_platform_connectors_only_read_and_start_switched_off(self):
        from ctl.manifest import mcp_review

        servers = [server for server in load_mcp_catalog(load()) if server.service_id in READ_ONLY_INFRASTRUCTURE]
        self.assertEqual({server.service_id for server in servers}, READ_ONLY_INFRASTRUCTURE)
        for server in servers:
            with self.subTest(server=server.id):
                self.assertFalse(server.preferred)
                review = mcp_review.load(server.id, server.review)
                self.assertEqual({tool.access for tool in review.tools.values()}, {"read"})

    def test_uninstalled_application_mcp_cards_are_hidden(self):
        registry = load()
        with patch("ctl.chat.mcp_registry.ControlState.runtime", return_value=None):
            self.assertEqual(snapshot(registry, {})["servers"], [])

    def test_missing_credentials_explain_whether_mu3lab_can_create_them(self):
        result = self._snapshot({"mealie": "running", "actual-budget": "running"})
        servers = {server["service_id"]: server for server in result["servers"]}

        mealie, actual = servers["mealie"], servers["actual-budget"]
        self.assertEqual(mealie["state"], "authentication_required")
        self.assertTrue(mealie["auth"]["auto_provision"])
        self.assertIn("will be created", mealie["error"])

        self.assertEqual(actual["state"], "authentication_required")
        self.assertFalse(actual["auth"]["auto_provision"])
        self.assertIn("password", actual["error"])


if __name__ == "__main__":
    unittest.main()
