"""Community MCP servers run behind Mu3Lab's gate: alone, with no way out and without the app's key."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from ctl.catalog.registry import load as load_registry
from ctl.chat import person_connectors
from ctl.chat.mcp_catalog import load as load_connectors
from ctl.engine.hooks import load_app_hooks
from ctl.host.runtime import RuntimePaths
from ctl.manifest.catalog import cached

ROOT = Path(__file__).resolve().parents[1]
GATE = "platform/mcp-gate/Caddyfile"


def gated() -> list:
    return [connector for connector in load_connectors(load_registry()) if GATE in connector.include]


def compose(connector) -> dict:
    return yaml.safe_load((ROOT / connector.compose_dir / "docker-compose.yml").read_text(encoding="utf-8"))


class GateTests(unittest.TestCase):
    def test_the_server_is_alone_with_its_gate(self):
        self.assertEqual({connector.service_id for connector in gated()}, {"homebox", "radarr", "seerr", "sonarr"})
        for connector in gated():
            with self.subTest(connector=connector.id):
                project = compose(connector)
                server = project["services"]["server"]
                self.assertEqual(list(server["networks"]), ["inside"])
                self.assertEqual(project["networks"]["inside"], {"internal": True})
                self.assertNotIn("ports", server)
                self.assertTrue(server["read_only"])
                self.assertEqual(server["cap_drop"], ["ALL"])

    def test_the_server_never_gets_the_apps_key(self):
        for connector in gated():
            with self.subTest(connector=connector.id):
                services = compose(connector)["services"]
                keys = {f"${{{field['env']}:" for field in connector.credentials}
                given = str(services["server"]["environment"])
                self.assertFalse([key for key in keys if key in given])
                gate = next(service for name, service in services.items() if name != "server")
                # Without a value Compose refuses to start: Seerr would take a call without a person as its owner's.
                for key in keys:
                    self.assertIn(key + "?", str(gate["environment"]))

    def test_someones_own_copy_still_finds_its_server_and_its_gate(self):
        """A copy renames its services, so both sides call each other by names that stay."""
        for connector in gated():
            with self.subTest(connector=connector.id), tempfile.TemporaryDirectory() as folder:
                target = Path(folder) / "docker-compose.yml"
                target.write_text(yaml.safe_dump(compose(connector)), encoding="utf-8")
                person_connectors._renamed(target, "pabc")
                services = yaml.safe_load(target.read_text())["services"]
                gate = next(service for name, service in services.items() if not name.startswith("server"))
                wanted = gate["environment"]["MCP_SERVER"].split(":")[0]
                self.assertIn(wanted, services["server-pabc"]["networks"]["inside"]["aliases"])
                self.assertIn("gate", gate["networks"]["inside"]["aliases"])

    def test_the_gate_is_the_ingress_caddy_and_checks_both_sides(self):
        ingress = re.search(r"image: (caddy:\S+)", (ROOT / "apps/ingress/docker-compose.yml").read_text()).group(1)
        for connector in gated():
            self.assertIn(ingress, str(compose(connector)))
        rules = (ROOT / GATE).read_text()
        self.assertIn('header Authorization "Bearer {$MCP_AUTH_TOKEN}"', rules)
        self.assertIn('@server header {$APP_KEY_HEADER} "{$MCP_AUTH_TOKEN}"', rules)
        self.assertEqual(rules.count("respond 401"), 2)


class SeerrIdentityTests(unittest.TestCase):
    def test_chat_never_acts_as_seerrs_own_first_account(self):
        app = cached().get("seerr")
        hooks = load_app_hooks(app)
        module = type(hooks).person_connector_credentials.__globals__
        with tempfile.TemporaryDirectory() as folder:
            paths = RuntimePaths(Path(folder))
            (paths.projects / "seerr").mkdir(parents=True)
            (paths.projects / "seerr" / ".env").write_text("SEERR_API_KEY=key\n")
            person = {"username": "kid"}
            for user, answer in (({"id": 7}, {"api_key": "key", "user_id": "7"}), ({"id": 1}, None), (None, None)):
                with self.subTest(user=user), patch.dict(module, _seerr_user=lambda *_args, found=user: found):
                    if answer:
                        self.assertEqual(
                            hooks.person_connector_credentials(app, "seerr-community", person, paths), answer
                        )
                        continue
                    with self.assertRaises(RuntimeError):
                        hooks.person_connector_credentials(app, "seerr-community", person, paths)


if __name__ == "__main__":
    unittest.main()
