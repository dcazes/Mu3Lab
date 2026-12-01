"""Curated provider and SurfSense MCP MVP contracts."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ctl.ai.provider_catalog import catalog, get, prefix_warning
from ctl.engine.core_wiring import configure
from ctl.host.runtime import RuntimePaths
from ctl.store.providers import save
from ctl.tasks.control_state import ControlState
from ctl.tasks.jobs import JobStore
from tests.support import render_core_projects


class ProviderCatalogTests(unittest.TestCase):
    def test_exact_curated_provider_ids(self):
        self.assertEqual(
            [item["id"] for item in catalog()],
            [
                "cerebras",
                "google",
                "groq",
                "huggingface",
                "nvidia",
                "openrouter",
                "mistral",
                "zhipu",
            ],
        )

    def test_prefix_is_advisory_and_arbitrary_provider_is_rejected(self):
        self.assertIn("usual gsk_", prefix_warning("groq", "unusual-key"))
        self.assertEqual(prefix_warning("groq", "gsk_valid-shape"), "")
        with self.assertRaisesRegex(ValueError, "curated catalog"):
            get("arbitrary")

    def test_only_verified_enabled_connection_reaches_routing(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            render_core_projects(paths)
            save("groq", "Groq", "gsk_private", paths)
            state = ControlState(paths.runtime / "mu3lab.db")
            state.set_provider("groq", "Groq", state="degraded")
            self.assertEqual(configure(paths)["provider_count"], 0)
            state.set_provider("groq", "Groq", state="verified", verified=True)
            self.assertEqual(configure(paths)["provider_count"], 1)
            state.set_provider("groq", "Groq", enabled=False, state="disabled")
            wiring = configure(paths)
            self.assertEqual(wiring["provider_count"], 0)
            # Listed as off: FreeLLMAPI's import never removes a key that is merely left out.
            keys = json.loads((paths.projects / "freellmapi" / "freellmapi.config.json").read_text(encoding="utf-8"))[
                "keys"
            ]
            self.assertEqual([(key["platform"], key["enabled"]) for key in keys], [("groq", False)])

    def test_successful_provider_verification_queues_verification_only_job(self):
        from ctl.ai.provider_ops import execute_claimed

        with tempfile.TemporaryDirectory() as tmp:
            database = Path(tmp) / "control.sqlite3"
            state = ControlState(database)
            state.set_provider("groq", "Groq", state="verifying")
            store = JobStore(database)
            core = store.create(kind="lifecycle", service_id="core-suite", action="install", actor="owner")
            store.transition(core["id"], "waiting_for_confirmation", actor="owner", detail="provider required")
            provider = store.create(kind="wiring", service_id="provider:groq", action="verify", actor="owner")
            claimed = store.claim("worker")
            self.assertEqual(claimed["id"], provider["id"])
            from ctl.ai.provider_ops import StreamProbe

            with (
                patch("ctl.ai.provider_ops.ControlState.runtime", return_value=state),
                patch(
                    "ctl.ai.provider_ops._verify",
                    return_value=StreamProbe(True, 200, "groq/model-a", "model-a", "", "passed"),
                ),
                patch("ctl.ai.provider_ops._reconcile", return_value=(True, "ready", [])),
            ):
                execute_claimed(store, claimed, "worker", Path(tmp))
            jobs = store.jobs(limit=10)
            self.assertTrue(
                any(
                    item["service_id"] == "core-suite" and item["state"] == "queued" and item["action"] == "verify"
                    for item in jobs
                )
            )
            self.assertTrue(any(item["id"] == core["id"] and item["state"] == "cancelled" for item in jobs))


class ConnectorTokenTests(unittest.TestCase):
    def test_mcp_token_prefix_is_enforced_without_storing_password(self):
        from ctl.catalog.registry import load
        from ctl.chat import mcp_config
        from ctl.chat.mcp_catalog import load as load_catalog

        server = next(item for item in load_catalog(load()) if item.id == "outline-builtin")
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            with patch("ctl.chat.mcp_registry.RuntimePaths", return_value=paths):
                with self.assertRaisesRegex(ValueError, "ol_api_"):
                    mcp_config.write(server, {"api_key": "not-a-personal-token"})
                token = "ol_" + "api_test-value"
                mcp_config.write(server, {"api_key": token})
                path = paths.projects / "mcp-outline-builtin" / ".env"
                from ctl.store.env_secrets import read_runtime_env

                self.assertEqual(read_runtime_env(path)["MCP_AUTH_TOKEN"], token)
                content = path.read_text()
                self.assertNotIn("PASSWORD", content)


if __name__ == "__main__":
    unittest.main()
